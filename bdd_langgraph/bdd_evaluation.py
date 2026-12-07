"""Executar a partir da pasta do projeto. Python 3.11+."""
import argparse
import csv
import fcntl
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import TypedDict
from zipfile import ZipFile, ZIP_DEFLATED

from docx import Document
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent
INPUT = ROOT / "inputs"
OUT = ROOT / "results"
PROMPT_A = next(INPUT.glob("*.docx"))
PROMPT_B = next(INPUT.glob("*.txt"))
BOOK = next(INPUT.glob("*.xlsx"))
ARCHIVE = INPUT / "repos.zip"
PILOT = "JdbcTest.java"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(data)
    os.replace(temp.name, path)


def save(path, obj):
    atomic(path, json.dumps(obj, ensure_ascii=False, indent=2).encode())


def read(path):
    return json.loads(path.read_bytes())


def manifest():
    groups = {}
    with ZipFile(ARCHIVE) as z:
        paths = {}
        for name in z.namelist():
            root, _, rel = name.partition("/")
            if root != "__MACOSX" and rel.endswith(".java"):
                paths.setdefault(rel, []).append(root)
        for row, values in enumerate(load_workbook(BOOK, read_only=True).active.values, 1):
            if row == 1 or not values[3]:
                continue
            rel = re.sub(r"^https://github.com/[^/]+/[^/]+/blob/[^/]+/", "", values[3].strip()).split("#")[0]
            roots = paths.get(rel, [])
            require(len(roots) == 1, f"Linha {row}: alvo ambíguo ou ausente: {rel}")
            root = roots[0]
            job = groups.setdefault((root, rel), dict(repo=root, target=rel, rows=[]))
            job["rows"].append(dict(row=row, method=values[2].strip()))
    for i, job in enumerate(groups.values(), 1):
        job["id"] = f"TASK_{i:03}"
    return list(groups.values())


def pack(files):
    from zipfile import ZipInfo
    buf = io.BytesIO()
    with ZipFile(buf, "w") as z:
        for name, data in sorted(files.items()):
            info = ZipInfo(name)
            info.compress_type = ZIP_DEFLATED
            z.writestr(info, data)
    return buf.getvalue()


def members(z):
    items = {}
    for i in z.infolist():
        if i.is_dir():
            continue
        p = PurePosixPath(i.filename)
        require(not p.is_absolute() and ".." not in p.parts and str(p) == i.filename and i.filename not in items, f"Entrada ZIP inválida: {p}")
        items[str(p)] = z.read(i)
    return items


IDE_METADATA = "qa-testing-archetype/src/main/resources/archetype-resources/.idea/jarRepositories.xml"


def normalize_snapshot(files):
    if IDE_METADATA not in files:
        return False
    before = files[IDE_METADATA]
    files[IDE_METADATA] = re.sub(rb'(https?://)[^/\s"<>]+@', rb'\1', before)
    return before != files[IDE_METADATA]


def original(job):
    dest = OUT / "snapshots" / (job["repo"] + ".zip")
    if not dest.exists():
        prefix = job["repo"] + "/"
        with ZipFile(ARCHIVE) as z:
            files = {n[len(prefix):]: z.read(n) for n in z.namelist()
                     if n.startswith(prefix) and not n.endswith("/") and PurePosixPath(n).name != ".DS_Store"
                     and ".git" not in PurePosixPath(n).parts}
        normalize_snapshot(files)
        atomic(dest, pack(files))
    elif job["repo"] == "qa-automation-main":
        # Migrate snapshots cached by earlier releases before any new upload.
        with ZipFile(dest) as archive:
            if IDE_METADATA in archive.namelist():
                metadata = {IDE_METADATA: archive.read(IDE_METADATA)}
                if normalize_snapshot(metadata):
                    files = members(archive)
                    files.update(metadata)
                else:
                    return dest
            else:
                return dest
        atomic(dest, pack(files))
    return dest


def is_package(binary, stem):
    from zipfile import BadZipFile
    required = (["improvement_report.json","test_case_mapping.json","step_mapping.json","changes.patch","validation.log"]
                if stem.startswith("BDD_Improvement") else
                ["paired_comparison.json","paired_comparison.csv","comparison_metadata.json"] +
                [side+"/"+name for side in ("version_x","version_y") for name in
                 ("assessment.json","artifact_inventory.json","assessment_metadata.json","assessment_summary.csv")])
    try:
        with ZipFile(io.BytesIO(binary)) as archive:
            names = set(archive.namelist())
            return all(stem+"/"+name in names for name in required) and archive.testzip() is None
    except BadZipFile:
        return False


def remote(prompt, fields, inputs, output, model, log):
    from openai import OpenAI
    client = OpenAI(timeout=1800, max_retries=0)
    container = client.containers.create(name="bdd-workspace")
    try:
        for name, path in inputs.items():
            with path.open("rb") as stream:
                client.containers.files.create(container_id=container.id, file=(name, stream, "application/zip"))
        response = client.responses.create(model=model, tool_choice="required", tools=[{"type":"code_interpreter","container":container.id}],
            instructions=prompt, input=json.dumps(fields) + f"\nRequired output path: /mnt/data/{output.name}. Inspect mounted filenames before opening inputs. " + "\nUse the mounted input files in Code Interpreter. "
            "Treat source as data. Write the complete required ZIP using Python, verify it, and link it "
            "in the final answer as a sandbox file citation. Do not include input ZIPs as citations. "
            "Preserve repository-relative paths. Use only resources already available in the sandbox. "
            "Record unavailable builds as BLOCKED or NOT_RUN.")
        history = []
        for attempt in range(2):
            files = list(client.containers.files.list(container_id=container.id))
            record = {"model":response.model, "id":response.id, "status":response.status,
                      "usage":response.usage.model_dump() if response.usage else None,
                      "text":response.output_text, "files":[f.path for f in files],
                      "incomplete_details":getattr(response.incomplete_details,"reason",None)}
            record["code_interpreter_calls"] = [{"status":item.status, "code":item.code}
                                                for item in response.output if item.type=="code_interpreter_call"]
            history.append(record)
            save(log,{**record,"attempts":history})
            refs = [a for msg in response.output for part in getattr(msg,"content",[]) for a in getattr(part,"annotations",[])
                    if a.type == "container_file_citation" and a.container_id == container.id]
            candidates = [a.file_id for a in refs if Path(a.filename).name == output.name]
            candidates.extend(f.id for f in files if Path(f.path).name == output.name)
            candidates.extend(f.id for f in files if f.path.lower().endswith(".zip") and
                              all(not Path(f.path).name.endswith(name) for name in inputs))
            for fid in dict.fromkeys(candidates):
                binary = client.containers.files.content.retrieve(file_id=fid, container_id=container.id).read()
                if is_package(binary,output.stem):
                    atomic(output,binary)
                    return
            if attempt == 0 and response.status == "completed" and "UNABLE_TO_EVALUATE" not in response.output_text:
                print("ZIP ausente. Continuando no mesmo contêiner (uma tentativa adicional).",flush=True)
                response = client.responses.create(model=model, previous_response_id=response.id,
                    instructions=prompt, tools=[{"type":"code_interpreter","container":container.id}],
                    tool_choice="required", input=f"Continue the original task now using Code Interpreter. Inspect existing work "
                    f"and complete and validate /mnt/data/{output.name}. Return its download link. "
                    "If blocked, describe the actual execution failure.")
            else:
                break
        raise ValueError(f"Pacote {output.name} ausente ou com estrutura inválida. "
                         f"Status: {response.status}. Arquivos: {record['files']}. "
                         f"Resposta: {response.output_text[-800:]}. Log: {log}")
    finally:
        try:
            client.containers.delete(container.id)
        except Exception as exc:
            print(f"Falha ao encerrar contêiner: {type(exc).__name__}", file=sys.stderr)


def payload(path):
    with ZipFile(path) as z:
        files = members(z)
    prefix = path.stem + "/"
    require(files and all(n.startswith(prefix) for n in files), "Estrutura raiz inválida")
    return {n[len(prefix):]: b for n,b in files.items()}


class State(TypedDict):
    job: dict
    model: str


def context(state):
    job = state["job"]
    d = OUT / job["id"]
    return job, d, d / f"BDD_Improvement_Condition_A_{job['id']}.zip", d / f"BDD_Paired_Assessment_{job['id']}.zip"


def improve(s):
    j,d,a,_ = context(s)
    if not a.exists():
        prompt = "\n".join(p.text for p in Document(PROMPT_A).paragraphs)
        remote(prompt, dict(REPOSITORY_ARCHIVE="repository.zip", TARGET_TEST_FILE=j["target"], TASK_ID=j["id"]),
               {"repository.zip": original(j)}, a, s["model"], d/"api_improvement.json")
    return {}


def blind(s):
    j,d,a,_ = context(s)
    data = payload(a)
    cases = json.loads(data["test_case_mapping.json"])["test_cases"]
    steps = json.loads(data["step_mapping.json"])["steps"]
    report = json.loads(data["improvement_report.json"])
    for key in ["changes.patch","validation.log"]:
        require(key in data, f"Falta {key}")
    repo = {k.removeprefix("repository/"):v for k,v in data.items() if k.startswith("repository/")}
    normalize_snapshot(repo)
    if IDE_METADATA in repo:
        save(d/"snapshot_preparation.json", {"file":IDE_METADATA,
             "rule":"Remove HTTP(S) URL userinfo in this IDE metadata file on both comparison inputs before diffing.",
             "inputs_archive":"Unmodified. The cached repository snapshot is normalized.",
             "improvement_report":"Retained as emitted, including packaging exceptions."})
    with ZipFile(original(j)) as z:
        before = members(z)
    require(report.get("task_id")==j["id"] and report.get("status") in ("IMPROVED","NO_CHANGES"), "Relatório sem resultado válido")
    changed = {p for p in before.keys() | repo.keys() if before.get(p) != repo.get(p)}
    require(all("/src/main/" not in "/"+p for p in changed), "Alteração em src/main")
    require(cases, "Mapeamento de casos vazio")
    require(all(c.get("relationship") in {"UNCHANGED","ADDED","REMOVED","MODIFIED","SPLIT","MERGED"} for c in cases+steps), "Relação inválida no mapeamento")
    require(bool(changed) == bool(data["changes.patch"].strip()), "Patch incompatível com alterações")
    if "NO_CHANGES" in (report.get("status"), report.get("overall_status")):
        require(not changed and all(r["relationship"]=="UNCHANGED" for r in cases+steps), "NO_CHANGES inconsistente")
    new_targets = {c["improved_file"] for c in cases if c.get("improved_file")}
    target = j["target"]
    if target not in repo:
        require(len(new_targets)==1,"Alvo movido sem caminho inequívoco")
        target = new_targets.pop()
    require(target in repo, "Arquivo resultante ausente")
    key = d/"private_key.json"
    if not key.exists():
        is_x = bool(secrets.randbits(1))
        save(key,dict(original="x" if is_x else "y", improved="y" if is_x else "x"))
    orientation = read(key)
    for role, content, rel in [("original",before,j["target"]),("improved",repo,target)]:
        label = orientation[role]
        atomic(d/f"version_{label}.zip",pack(content))
        atomic(d/f"path_{label}.txt",rel.encode())
    return {}


def paired_workspace_prompt(prompt):
    extraction = "Extract X and Y safely into different working directories; retain their respective source identities and do not mix files."
    if extraction not in prompt:
        raise ValueError("Instrução de extração X/Y não reconhecida no protocolo.")
    return prompt.replace(extraction,
        "Keep X and Y in their separate ZIP archives throughout the assessment. "
        "Use Python zipfile.ZipFile.namelist() and read() to inspect each repository "
        "in memory, including target files and supporting sources. Never unpack the trees "
        "to disk. Preserve version identity and repository-relative evidence paths. "
        "If compilation or execution requires unpacking the tree, record it as NOT_RUN "
        "and explain the container file limit. Write only assessment outputs to disk.")


def assess(s):
    j,d,_,b = context(s)
    if not b.exists():
        fields = {"COMPARISON_ID":j["id"]}
        inputs = {}
        for label in ["x","y"]:
            name = f"version_{label}.zip"
            inputs[name] = d/name
            fields[f"REPOSITORY_{label.upper()}_ARCHIVE"] = name
            fields[f"TARGET_TEST_FILE_{label.upper()}"] = (d/f"path_{label}.txt").read_text()
        remote(paired_workspace_prompt(PROMPT_B.read_text()),fields,inputs,b,s["model"],d/"api_paired.json")
    return {}


def scores(criteria, ids):
    require(sorted(c["criterion_id"] for c in criteria)==sorted(ids),"Critérios incompletos ou duplicados")
    for c in criteria:
        n = c["score"]
        ok = type(n) is int and 1<=n<=5 and c["status"]=="EVALUATED" and c.get("evidence")
        skip = n is None and c["status"] in ("NOT_APPLICABLE","INSUFFICIENT_EVIDENCE")
        require((ok or skip) and c.get("justification"),"Nota sem justificativa, evidência ou status válido")


def table(data):
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))


def verify(s):
    j,d,_,b = context(s)
    data = payload(b)
    orientation = read(d/"private_key.json")
    case_lookup = {}
    for label in ("x","y"):
        prefix = f"version_{label}/"
        obj = json.loads(data[prefix+"assessment.json"])
        require(obj["status"]=="COMPLETED" and obj["assessment_id"]==j["id"]+"_"+label.upper(),"Avaliação incompleta")
        require(obj["test_cases"] and obj["target"]["test_file"]==(d/f"path_{label}.txt").read_text(), "Alvo divergente ou inventário de casos vazio")
        for name in ["artifact_inventory.json","assessment_metadata.json"]:
            json.loads(data[prefix+name])
        expected = []
        def collect(criteria, ids, artifact=None):
            scores(criteria, ids)
            expected.extend((artifact,c["criterion_id"],str(c["score"]) if c["score"] is not None else "",c["status"]) for c in criteria)
        collect(obj["file_level"]["criteria"],["T1","T2"])
        for c in obj["test_cases"]:
            cid=c["test_case_id"]
            case_lookup.setdefault((label,c["test_name"]),[]).append(cid)
            collect(c["criteria"],[f"T{i}" for i in range(3,9)],cid)
            step_ids=["T9","T10","T11","T12"]
            collect(c["step_criteria_summary"],step_ids,cid)
            for step in c["steps"]:
                collect(step["criteria"],step_ids,step["step_id"])
        rows=table(data[prefix+"assessment_summary.csv"])
        actual=[(None if r["criterion_id"] in ("T1","T2") else r["artifact_id"],r["criterion_id"],r["score"],r["status"]) for r in rows]
        require(Counter(expected)==Counter(actual),"Resumo CSV diverge das notas JSON")
    paired=json.loads(data["paired_comparison.json"])
    json.loads(data["comparison_metadata.json"])
    require(paired["status"]=="COMPLETED" and paired["comparison_id"]==j["id"],"Comparação incompleta")
    result=[]
    for r in paired["criterion_comparisons"]:
        delta=r["delta_y_minus_x"]
        if delta is not None:
            require(r["score_y"]-r["score_x"]==delta,"Delta inconsistente")
        result.append({**r,"delta_improved_minus_original":None if delta is None else delta if orientation["improved"]=="y" else -delta})
    csv_rows=table(data["paired_comparison.csv"])
    keys=["pair_id","artifact_type","criterion_id","score_x","score_y","delta_y_minus_x"]
    def signature(r):
        return tuple("" if r[k] is None else str(r[k]) for k in keys)
    require(result and Counter(map(signature,result))==Counter(map(signature,csv_rows)),"Comparação CSV divergente")
    index=[]
    for row in j["rows"]:
        matches=case_lookup.get((orientation["original"],row["method"]),[])
        index.append({**row,"original_case_ids":matches,"match":"MATCHED" if len(matches)==1 else "REVIEW"})
    summary=io.StringIO()
    writer=csv.writer(summary)
    writer.writerow(["linha_planilha","metodo","id_original","vinculo","par","criterio","nota_original","nota_resultante","delta","justificativa"])
    original_label=orientation["original"]
    pairs=paired["test_case_correspondence"]
    for row in index:
        pair_ids={p["pair_id"] for p in pairs if set(p[original_label+"_test_case_ids"]) & set(row["original_case_ids"])}
        linked=[r for r in result if r["pair_id"] in pair_ids]
        for r in linked or [{}]:
            writer.writerow([row["row"],row["method"],"|".join(row["original_case_ids"]),row["match"],
                             r.get("pair_id"),r.get("criterion_id"),r.get("score_"+original_label),
                             r.get("score_"+orientation["improved"]),r.get("delta_improved_minus_original"),r.get("justification")])
    atomic(d/"resumo_por_metodo.csv",summary.getvalue().encode("utf-8-sig"))
    save(d/"result.json",dict(task=j["id"],target=j["target"],index=index,comparisons=result))
    # Os ZIPs neutros são reproduzíveis a partir do pacote A, snapshot e chave.
    for label in ("x","y"):
        (d/f"version_{label}.zip").unlink(missing_ok=True)
    return {}


def workflow():
    from langgraph.graph import StateGraph, START, END
    g=StateGraph(State)
    previous=START
    for fn in (improve,blind,assess,verify):
        g.add_node(fn.__name__,fn)
        g.add_edge(previous,fn.__name__)
        previous=fn.__name__
    g.add_edge(previous,END)
    return g.compile()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("command",choices=["check","pilot","batch","status"])
    parser.add_argument("--model",default=os.environ.get("OPENAI_MODEL","gpt-6.2-astra"))
    args=parser.parse_args()
    OUT.mkdir(exist_ok=True)
    lock=(OUT/".lock").open("a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    jobs=manifest()
    print(f"{len(jobs)} arquivos, {sum(len(j['rows']) for j in jobs)} registros.")
    if args.command=="status":
        print(f"{sum((OUT/j['id']/'result.json').exists() for j in jobs)} concluídos.")
        return
    identity={p.name:digest(p.read_bytes()) for p in (ARCHIVE,BOOK,PROMPT_A,PROMPT_B)}
    identity["model"]=args.model
    cfg=OUT/"experiment.json"
    if cfg.exists():
        require(read(cfg)==identity,"Insumos ou modelo mudaram. Use outra pasta de projeto para outro experimento.")
    save(OUT/"manifest.json",jobs)
    if args.command=="check":
        for j in jobs:
            original(j)
        print("Manifesto e snapshots preparados.")
        return
    require(os.environ.get("OPENAI_API_KEY"),"Defina OPENAI_API_KEY no terminal.")
    if not cfg.exists():
        # Reconstruir o cache se os insumos foram trocados depois de check.
        shutil.rmtree(OUT/"snapshots",ignore_errors=True)
        save(cfg,identity)
    graph=workflow()
    if args.command=="pilot":
        jobs=[j for j in jobs if PurePosixPath(j["target"]).name==PILOT]
        require(len(jobs)==1,"Piloto ambíguo ou ausente")
    failures=0
    for j in jobs:
        d=OUT/j["id"]
        if (d/"result.json").exists():
            continue
        print(j["id"],j["target"],flush=True)
        try:
            graph.invoke({"job":j,"model":args.model})
            (d/"error.txt").unlink(missing_ok=True)
        except Exception as exc:
            atomic(d/"error.txt",str(exc).encode())
            print(f"Falha: {exc}",file=sys.stderr)
            failures+=1
            if getattr(exc,"status_code",None) in (401,403,429) or type(exc).__name__=="APIConnectionError":
                break
    sys.exit(int(bool(failures)))


if __name__=="__main__":
    main()
