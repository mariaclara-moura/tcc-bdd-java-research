# Experimento BDD com LangGraph e OpenAI

Projeto para macOS e Linux, Python 3.11 ou superior. Os quatro insumos estão em `inputs/`. Cada tarefa trata o arquivo Java inteiro e parte do mesmo snapshot original do repositório. A planilha liga as observações aos métodos.

## Instalação e conferência

Abra o terminal na pasta que contém este README.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python bdd.py check
```

Confira a saída de 192 arquivos e 579 registros. O comando prepara um manifesto e sete snapshots locais. Para reabrir o ambiente em outro terminal, use novamente `source .venv/bin/activate`.

## Piloto

A chave precisa ter acesso à Responses API e ao Code Interpreter. Configure-a no terminal. O comando abaixo pede a chave com entrada oculta em bash ou zsh.

```bash
export OPENAI_API_KEY="$(python -c 'from getpass import getpass; print(getpass("Chave da API: "))')"
export OPENAI_MODEL=gpt-4.1
python bdd.py pilot
```

O modelo é configurável. Escolha um modelo com suporte ao Code Interpreter disponível na sua conta. Use a mesma configuração em todas as execuções do experimento. O piloto envia o repositório da tarefa ao serviço da OpenAI. Cada estágio usa um contêiner próprio. Chamadas e uso de contêineres podem gerar cobrança. Para fixar as versões efetivamente instaladas no seu computador, execute `python -m pip freeze > ambiente.txt`.

## Conferir a saída

Em `results/TASK_001/`, abra `resumo_por_metodo.csv` e procure os métodos de JdbcTest. O CSV traz os critérios dos pares de casos associados às linhas da planilha. Consulte os JSONs e CSVs do ZIP comparativo para evidências, notas do arquivo, passos, casos novos e relações complexas. Um vínculo REVIEW exige inspeção, por exemplo quando métodos têm o mesmo nome.

O ZIP da Condition A inclui repository/, report, patch, mapeamentos e log nos nomes do protocolo. O segundo ZIP contém a avaliação cega X/Y. A chave privada local registra a orientação. Em result.json, delta_improved_minus_original expressa a nota da versão produzida menos a nota do original. Cada avaliação continua sendo um julgamento do modelo. Revise pelo menos os inventários, as evidências, as correspondências e o registro de execução dos testes Java antes do lote. O contêiner pode carecer de Java, Maven ou dependências do projeto.

## Lote e retomada

```bash
python bdd.py batch
python bdd.py status
```

O lote é sequencial. Repetir o comando reaproveita o piloto e os pacotes já baixados. A conclusão é gravada atomicamente após as verificações locais. Interrupções antes de baixar a resposta podem exigir outra chamada paga. Um bloqueio local impede dois processos simultâneos na mesma pasta. Experimentos com modelo ou insumos diferentes devem usar outra cópia do projeto e começar sem results/.

Em caso de erro, consulte error.txt e os metadados api_*.json da tarefa. Um ZIP rejeitado fica disponível para inspeção. Para repetir uma avaliação malformada, mova o ZIP comparativo rejeitado para fora da pasta da tarefa e repita o comando. Para substituir a melhoria, arquive a pasta inteira dessa tarefa antes de recomeçar, para não misturar versões. Falhas de autenticação, cota e conexão interrompem o lote. A API pode produzir respostas incompletas, especialmente em arquivos grandes. O programa não fraciona uma avaliação em vários julgamentos.

## Implementação

bdd.py define o manifesto, a interface de linha de comando e quatro nós LangGraph: improve, blind, assess e verify. O nó blind monta ZIPs neutros com a mesma rotina, sem os relatórios externos ao repositório. verify confere, entre outros itens, distribuição dos critérios, notas, evidência presente, consistência numérica JSON/CSV e sentido dos deltas. As verificações estruturais não comprovam a correção científica da avaliação nem a equivalência semântica do código. Os hashes dos quatro insumos ficam em experiment.json e os metadados de cada resposta incluem modelo reportado, ID e uso. Nenhuma operação Git remota é necessária.
