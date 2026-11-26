#!/usr/bin/env python3
"""Gera Excel de avaliações BDD lado a lado (original vs melhorado).
Uso:
 python gerar_tabela_bdd.py --original original.zip --final final.zip --mapping melhoria.zip --output tabela.xlsx
Opcional: omita --mapping para alinhar apenas nomes únicos idênticos.
Dependências: artifact_tool.
"""
import argparse, json, zipfile, re
from collections import defaultdict
from pathlib import Path
from artifact_tool import Workbook, SpreadsheetFile


def zip_json(filename, target):
    with zipfile.ZipFile(filename) as z:
        found = [n for n in z.namelist() if n.split('/')[-1] == target]
        if len(found) != 1:
            raise ValueError(f'{filename}: esperado um {target}, encontrados {len(found)}')
        return json.loads(z.read(found[0]))


def score(criteria, code):
    for item in criteria or []:
        if item.get('criterion_id') == code:
            return item.get('score')
    return None


def norm(s):
    return re.sub(r'\s+', '', s or '')


def name(c):
    return c.get('test_name') or c.get('test_case_id') or 'Sem nome'


def make_pairs(orig, final, mapping):
    oc, fc = orig['test_cases'], final['test_cases']
    # Match the stable original IDs to original assessment, then mapping names to final assessment.
    # Final IDs are not reliable across independent executions.
    by_original_id = {x.get('test_case_id'):i for i,x in enumerate(oc)}
    orig_by_name = defaultdict(list)
    fin_by_name = defaultdict(list)
    for i,x in enumerate(oc):orig_by_name[name(x)].append(i)
    for i,x in enumerate(fc):fin_by_name[name(x)].append(i)
    pairs, used_o, used_f, warnings = [], set(), set(), []
    if mapping:
        for m in mapping.get('test_cases',[]):
            oi = by_original_id.get(m.get('original_id'))
            if oi is None and m.get('original_name'):
                candidates=[i for i in orig_by_name[m['original_name']] if i not in used_o]
                if len(candidates)==1: oi=candidates[0]
            fi = None
            if m.get('improved_name'):
                candidates=[i for i in fin_by_name[m['improved_name']] if i not in used_f]
                if len(candidates)==1: fi=candidates[0]
            if oi is not None and oi in used_o:oi=None
            if oi is not None:used_o.add(oi)
            if fi is not None:used_f.add(fi)
            pairs.append((oc[oi] if oi is not None else None,fc[fi] if fi is not None else None,m.get('relationship','INDEFINIDO')))
            if (m.get('original_id') and oi is None) or (m.get('improved_id') and fi is None):
                warnings.append('Mapeamento não resolvido: '+str(m.get('original_name'))+' -> '+str(m.get('improved_name')))
    # Independent fallback only by identical unique names.
    for oi, o in enumerate(oc):
        if oi in used_o:continue
        candidates=[i for i in fin_by_name[name(o)] if i not in used_f]
        if len(candidates)==1:
            fi=candidates[0]; used_f.add(fi);used_o.add(oi)
            pairs.append((o,fc[fi],'NOME_IGUAL'))
    for oi,o in enumerate(oc):
        if oi not in used_o:pairs.append((o,None,'SEM_PAREAMENTO'))
    for fi,f in enumerate(fc):
        if fi not in used_f:pairs.append((None,f,'ADDED / SEM_PAREAMENTO'))
    return pairs,warnings


def pair_steps(o,f,stepmap):
    """Only pair exact executable expressions or source-verified mapping references.
    Never pair by ordinal index or by numeric IDs from independent assessments."""
    os = o.get('steps',[]) if o else []
    fs = f.get('steps',[]) if f else []
    matched_o, matched_f, matches = set(),set(),{}
    by_key=defaultdict(list)
    for j, s in enumerate(fs):by_key[(s.get('stage'), norm(s.get('expression')))].append(j)
    for i,s in enumerate(os):
        candidates=[j for j in by_key[(s.get('stage'),norm(s.get('expression')))] if j not in matched_f]
        if len(candidates)==1:
            j=candidates[0]; matches[i]=j;matched_o.add(i);matched_f.add(j)
    # For modified expressions accept source-backed mapping only for UNIQUE exact expressions.
    if stepmap:
        for m in stepmap.get('steps',[]):
            if m.get('relationship') not in ('MODIFIED','UNCHANGED'):continue
            origins=[i for i,s in enumerate(os) if i not in matched_o and norm(s.get('expression'))==norm(m.get('original_expression'))]
            results=[j for j,s in enumerate(fs) if j not in matched_f and norm(s.get('expression'))==norm(m.get('improved_expression'))]
            if len(origins)==1 and len(results)==1:
                i,j=origins[0],results[0]
                matches[i]=j;matched_o.add(i);matched_f.add(j)
    result=[]
    for i,step in enumerate(os):
        j=matches.get(i)
        result.append((step,fs[j] if j is not None else None,'VERIFICADO' if j is not None else 'NÃO PAREADO'))
    for j,step in enumerate(fs):
        if j not in matched_f:result.append((None,step,'NOVO / NÃO PAREADO'))
    return result


def excel_col(n):
    out=''
    while n:
        n, rem=divmod(n-1,26);out=chr(65+rem)+out
    return out


def create(original, final, mapping, stepmap, output):
    pairs,warnings=make_pairs(original,final,mapping)
    # Blocks: file A-C; case E-L; step N-S; display includes all criteria in each block.
    file_rows=[]
    for desc,data in [('Original',original),('Melhorado',final)]:
        file_rows.append([desc,score(data['file_level'].get('criteria',[]),'T1'),score(data['file_level'].get('criteria',[]),'T2')])
    case_rows=[]; step_rows=[]; consolidated=[]
    for o,f,rel in pairs:
        for variant,record in [('Original',o),('Melhorado',f)]:
            if record:
                case_rows.append([name(record)+(' — Melhorado' if variant=='Melhorado' else ''),variant,*[score(record.get('criteria'),f'T{i}') for i in range(3,9)]])
                consolidated.append([name(record),variant,*[score(record.get('step_criteria_summary'),f'T{i}') for i in range(9,13)]])
            else:
                case_rows.append(['— não existe —',variant,*([None]*6)])
        step_rows_for_case = pair_steps(o,f,stepmap)
        for os,fs,confidence in step_rows_for_case:
            for variant,rec in [('Original',os),('Melhorado',fs)]:
                if rec:
                    step_rows.append([name(o or f),variant,rec.get('stage'),rec.get('expression'),confidence,*[score(rec.get('criteria'),f'T{i}') for i in range(9,13)]])
                else:
                    step_rows.append([name(o or f),variant,'','— não existe / não pareado —',confidence,None,None,None,None])
    # Side by side: 3+1+8+1+9 = 22 columns
    maxrows=max(len(file_rows),len(case_rows),len(step_rows))
    matrix=[]
    for ix in range(maxrows):
        a=file_rows[ix] if ix<len(file_rows) else [None]*3
        b=case_rows[ix] if ix<len(case_rows) else [None]*8
        c=step_rows[ix] if ix<len(step_rows) else [None]*9
        matrix.append(a+[None]+b+[None]+c)
    wb=Workbook.create();sh=wb.worksheets.add('Lado a lado')
    sh.merge_cells('A1:C1');sh.merge_cells('E1:L1');sh.merge_cells('N1:V1')
    sh.get_range('A1').values=[['TEST FILES']];sh.get_range('E1').values=[['TEST CASES']];sh.get_range('N1').values=[['STEPS — ocorrências individuais']]
    sh.get_range('A2:V2').values=[['Versão','T1','T2',None,'Test case','Versão','T3','T4','T5','T6','T7','T8',None,'Test case','Versão','Etapa','Expressão / operação','Pareamento','T9','T10','T11','T12']]
    if matrix:sh.get_range_by_indexes(2,0,len(matrix),22).values=matrix
    navy='#17324D'; blue='#246187'; soft='#EAF1F6'
    for r in ['A1:C1','E1:L1','N1:V1']:
        sh.get_range(r).format={'fill':navy,'font':{'color':'#FFFFFF','bold':True},'row_height':28,'vertical_alignment':'center'}
    sh.get_range('A2:V2').format={'fill':blue,'font':{'color':'#FFFFFF','bold':True},'row_height':25,'vertical_alignment':'center'}
    for column,width in {'A':21,'B':10,'C':10,'D':3,'E':54,'F':16,'G':9,'H':9,'I':9,'J':9,'K':9,'L':9,'M':3,'N':48,'O':16,'P':12,'Q':68,'R':23,'S':9,'T':9,'U':9,'V':9}.items():
        sh.get_range(f'{column}:{column}').format.column_width=width
    if maxrows:
        sh.get_range(f'A3:V{maxrows+2}').format.row_height=20
        sh.get_range(f'G3:L{maxrows+2}').format.horizontal_alignment='center'
        sh.get_range(f'S3:V{maxrows+2}').format.horizontal_alignment='center'
    sh.freeze_panes.freeze_rows(2)
    consol=wb.worksheets.add('Steps consolidados')
    consol.get_range('A1:F1').values=[['Test case','Versão','T9','T10','T11','T12']]
    if consolidated:consol.get_range_by_indexes(1,0,len(consolidated),6).values=consolidated
    consol.get_range('A1:F1').format={'fill':navy,'font':{'color':'#FFFFFF','bold':True},'row_height':26}
    consol.get_range('A:A').format.column_width=56;consol.get_range('B:B').format.column_width=17
    consol.get_range('C:F').format.column_width=13;consol.freeze_panes.freeze_rows(1)
    notes=wb.worksheets.add('Leia-me')
    lines=[
        ['COMO LER A PLANILHA',''],
        ['1','Blocos independentes, lado a lado: file T1-T2, test case T3-T8 e step individual T9-T12.'],
        ['2','As linhas Original/Melhorado dos test cases usam o mapeamento fornecido ou nome único igual.'],
        ['3','Os steps só são pareados quando expressão/etapa coincidem ou o mapeamento permite verificar a correspondência.'],
        ['4','Quando a segmentação é diferente, deixa-se NÃO PAREADO; não associar pelo número STEP_ORIG_XXX.'],
        ['5','A aba Steps consolidados mostra T9-T12 por test case; não confundir com notas individuais por step.'],
        ['6','Notas vazias significam artefato ausente ou critério sem nota; consultar assessment.json para status.'],
        ['7','Os resultados não demonstram compilação nem executabilidade do código modificado.'],
        ['8','Não somar todas as linhas como observações estatisticamente independentes.'],
        ['Avaliação original',original.get('assessment_id','')],
        ['Avaliação final',final.get('assessment_id','')],
        ['Casos original',len(original.get('test_cases',[]))],
        ['Casos final',len(final.get('test_cases',[]))],
        ['Steps originais',sum(len(x.get('steps',[])) for x in original['test_cases'])],
        ['Steps finais',sum(len(x.get('steps',[])) for x in final['test_cases'])],
        ['Avisos pareamento',len(warnings)],
    ]+[['Aviso',x] for x in warnings]
    notes.get_range_by_indexes(0,0,len(lines),2).values=lines
    notes.get_range('A:A').format.column_width=27; notes.get_range('B:B').format.column_width=115
    notes.get_range('A1:B1').format={'fill':navy,'font':{'color':'#FFFFFF','bold':True}}
    SpreadsheetFile.export_xlsx(wb).save(output)
    return {'test_cases_original':len(original['test_cases']),'test_cases_final':len(final['test_cases']),'steps_original':sum(len(x.get('steps',[])) for x in original['test_cases']),'steps_final':sum(len(x.get('steps',[])) for x in final['test_cases']),'rows':maxrows,'warnings':len(warnings)}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--original',required=True)
    p.add_argument('--final',required=True)
    p.add_argument('--mapping',help='ZIP da melhoria (test_case_mapping.json + step_mapping.json)')
    p.add_argument('--output',default='Tabela_BDD_Lado_a_Lado.xlsx')
    args=p.parse_args()
    orig=zip_json(args.original,'assessment.json');final=zip_json(args.final,'assessment.json')
    mapping=zip_json(args.mapping,'test_case_mapping.json') if args.mapping else None
    stepmap=zip_json(args.mapping,'step_mapping.json') if args.mapping else None
    result=create(orig,final,mapping,stepmap,args.output)
    print('Arquivo gerado:',args.output,'\nResumo:',result)

if __name__=='__main__':main()
