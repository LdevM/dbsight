<div align="center">

# dbsight

**Veja o seu banco de dados inteiro como um grafo e descubra o que otimizar.**

Relacionamentos, tabelas órfãs, índices faltando, chaves estrangeiras não declaradas e mais,<br>
numa página interativa gerada com um único comando.

[![CI](https://github.com/LdevM/dbsight/actions/workflows/ci.yml/badge.svg)](https://github.com/LdevM/dbsight/actions/workflows/ci.yml)
[![Licença: MIT](https://img.shields.io/badge/licen%C3%A7a-MIT-blue.svg)](https://github.com/LdevM/dbsight/blob/main/LICENSE)
[![PyPI](https://img.shields.io/pypi/v/dbsight)](https://pypi.org/project/dbsight/)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Bancos](https://img.shields.io/badge/testado%20em-PostgreSQL%20%C2%B7%20MySQL%20%C2%B7%20SQLite-success)

**[▶ Demo online](https://ldevm.github.io/dbsight/)** · [English](https://github.com/LdevM/dbsight/blob/main/README.md) · [Começo rápido](#começo-rápido) · [O que é verificado](#o-que-o-dbsight-verifica) · [Como contribuir](https://github.com/LdevM/dbsight/blob/main/CONTRIBUTING.md)

<a href="https://ldevm.github.io/dbsight/"><img src="https://raw.githubusercontent.com/LdevM/dbsight/main/docs/images/overview.png" alt="dbsight mostrando um banco de e-commerce como grafo, com tabelas órfãs em vermelho e a lista de problemas na lateral" width="100%"></a>

</div>

## Por quê

Bancos de dados crescem por acúmulo. Depois de alguns anos ninguém sabe quais
tabelas ainda são usadas, quais relações nunca foram declaradas ou por que aquele
`JOIN` ficou lento. Ferramentas de diagrama ER desenham caixinhas; **o dbsight
também diz o que está errado com elas**:

- **Tabelas jogadas**: nenhuma chave estrangeira entrando ou saindo, muitas vezes restos de uma funcionalidade antiga.
- **Relações que só existem no nome**: `wishlists.user_id` sem nenhuma constraint por trás.
- **Chaves estrangeiras sem índice**: a causa clássica de JOIN lento e de lock em DELETE.
- **Ilhas e ciclos**: grupos de tabelas desconectados do resto, referências circulares.
- **Problemas estruturais**: tabelas sem chave primária, índices redundantes, tipos diferentes nos dois lados de uma relação.

Cada achado vem com uma explicação e, quando possível, o SQL para corrigir.

## Funcionalidades

- 🕸️ **Grafo interativo**: zoom, busca, filtros e vários layouts. Clique numa tabela para ver colunas, índices, relações e problemas.
- 📏 **Tamanho em disco**: tamanho das tabelas e dos índices nos detalhes, nós dimensionados pelo tamanho em disco se quiser, e problemas que dizem quanto espaço a correção libera.
- 🔍 **15 regras de análise** focadas em performance e integridade ([lista completa](#o-que-o-dbsight-verifica)).
- 🪟 **Views e materialized views** como nós próprios, ligadas às tabelas e views que leem (pelo catálogo do banco, nunca no chute), com a definição SQL nos detalhes.
- 🧠 **Relações inferidas**: encontra colunas `<coisa>_id` que apontam para uma tabela `<coisas>` sem FK, e desenha como linha tracejada.
- 📄 **Um único arquivo HTML autocontido**: funciona offline, sem servidor, fácil de anexar num ticket ou PR.
- 📚 **Relatórios que escalam**: num schema grande, uma regra que dispara 40 vezes vira um bloco só (a explicação uma vez, a lista, um script SQL), com uma lista "comece por aqui" das primeiras correções, `--group-by rule|table`, `--explain REGRA` e `--min-severity`. Veja [O relatório no terminal](#o-relatório-no-terminal).
- 🧾 **Contexto para assistentes de IA**: `dbsight context` gera um Markdown compacto para colar no Claude, Cursor ou ChatGPT: cada tabela numa linha, os achados com ids estáveis e SQL de correção, e os avisos que impedem o assistente de chutar. Veja [Contexto para assistentes de IA](#contexto-para-assistentes-de-ia).
- 🤖 **Pronto para CI**: `dbsight report --fail-on high` quebra o build quando alguém cria uma tabela sem chave primária. Num banco que já existe, um [baseline](#aceitando-os-achados-que-já-existem-baseline) aceita os achados de hoje como dívida conhecida, e o CI só quebra com os novos.
- ⚙️ **Configuração do projeto**: limites, regras ignoradas (no geral, por tabela ou um achado pelo id) e opções padrão em `dbsight.toml` ou `pyproject.toml`; os relatórios sempre listam o que foi ignorado. Veja [Configuração](#configuração-dbsighttoml).
- 🔀 **Diff de schema**: `dbsight diff` mostra o que uma migration adicionou, removeu ou alterou, e quais achados ela trouxe ou resolveu, em texto, comentário de PR em Markdown ou JSON.
- 🔁 **Exportações**: Mermaid (renderiza no GitHub), Graphviz DOT, JSON, Markdown.
- 🔒 **Somente leitura, garantido**: lê apenas os metadados do catálogo, em transações somente leitura. Seus dados nunca são lidos (exceto a contagem de linhas opcional no SQLite) e nunca saem da sua máquina.
- 🗄️ **Qualquer banco suportado pelo SQLAlchemy**: testado no CI com PostgreSQL, MySQL e SQLite; SQL Server, Oracle, MariaDB e outros devem funcionar pelos seus dialetos do SQLAlchemy (relatos são bem-vindos!).

## Docker

Sem Python instalado na máquina:

```bash
docker build -t dbsight https://github.com/LdevM/dbsight.git
docker run --rm -v "$PWD:/out" dbsight html "$DATABASE_URL" -o /out/dbsight.html
```

A imagem usa `python:3.13-slim` com o extra `all`, então PostgreSQL e MySQL funcionam de imediato. SQL Server fica de fora de propósito: o `pyodbc` precisa das bibliotecas ODBC da Microsoft e isso acrescenta uns 200 MB.

No Linux com Docker, adicione `--user "$(id -u):$(id -g)"` ao `docker run`; sem isso o relatório fica com o root como dono. Dentro do contêiner, `localhost` é o próprio contêiner: para um banco na sua máquina, use `--network host` no Linux ou o host `host.docker.internal` no Docker Desktop.

## Começo rápido

Só quer dar uma olhada? Abra a **[demo online](https://ldevm.github.io/dbsight/)**: a página que o `dbsight demo` gera, direto no navegador, sem instalar nada.

```bash
pipx install dbsight          # ou: pip install dbsight

dbsight demo        # abre o grafo de um banco de e-commerce de exemplo
```

Depois aponte para o seu banco:

```bash
dbsight html postgresql://usuario:senha@localhost:5432/meubanco --open
```

> Você precisa do driver do seu banco: `pip install "dbsight[postgres]"`, `"dbsight[mysql]"`
> ou instale o driver diretamente (`psycopg`, `pymysql`, `pyodbc`, `oracledb`...). SQLite funciona sem nada extra.

## Como usar

### Conectando

O dbsight aceita qualquer [URL do SQLAlchemy](https://docs.sqlalchemy.org/en/20/core/engines.html#database-urls),
o caminho de um arquivo SQLite ou um snapshot JSON gerado pelo próprio dbsight.

| Banco | Exemplo |
|---|---|
| PostgreSQL | `postgresql+psycopg://usuario:senha@host:5432/banco` |
| MySQL / MariaDB | `mysql+pymysql://usuario:senha@host:3306/banco` |
| SQLite | `./app.db` ou `sqlite:///caminho/para/app.db` |
| SQL Server | `mssql+pyodbc://usuario:senha@host/banco?driver=ODBC+Driver+18+for+SQL+Server` |
| Oracle | `oracle+oracledb://usuario:senha@host:1521/?service_name=XEPDB1` |
| Snapshot | `schema.json` (gerado com `dbsight export ... -f schema`) |

Para não deixar a senha no histórico do terminal, omita a URL e use a variável `DATABASE_URL`:

```bash
export DATABASE_URL=postgresql://leitura@db.interno/loja
dbsight html --open
```

### Comandos

| Comando | O que faz |
|---|---|
| `dbsight html [URL]` | Gera o grafo interativo (`dbsight.html` por padrão). `--open` abre no navegador. |
| `dbsight report [URL]` | Mostra os achados. `-v` explica cada um e mostra o SQL da correção. `-f markdown\|json` para outros formatos. `--fail-on SEVERIDADE` sai com código 1 se houver achado dessa severidade ou pior (achados aceitos no baseline não contam). `--fail-on-stale` também sai com 1 quando uma entrada do baseline ou um id de `[[ignore]]` não bate mais com nenhum achado. Opções de layout abaixo. |
| `dbsight export [URL]` | `-f mermaid` (diagrama ER), `dot` (Graphviz), `json` (relatório completo) ou `schema` (snapshot para analisar depois, sem conexão). |
| `dbsight diff ANTES [DEPOIS]` | Compara dois schemas (snapshot, URL ou arquivo SQLite, em qualquer combinação; `DEPOIS` usa `$DATABASE_URL` por padrão): tabelas, colunas, chaves primárias, foreign keys, índices e views adicionados, removidos ou alterados, mais os achados que a mudança trouxe ou resolveu. `-f markdown\|json`, `-v`, `--explain`, `--min-severity`, `--no-fold` e `--fail-on SEVERIDADE` (só achados *novos* contam). Veja [Revisando migrations](#revisando-migrations-diff-de-schema). |
| `dbsight context [URL]` | Markdown compacto para assistentes de IA: schema, achados com ids estáveis e SQL, e avisos. `-o ARQUIVO`, `--focus GLOB`, `--depth N`, `--full`, `--max-tokens N`. Veja [Contexto para assistentes de IA](#contexto-para-assistentes-de-ia). |
| `dbsight baseline [URL]` | Grava todos os achados atuais em `dbsight-baseline.json` (ou `-o ARQUIVO`, ou `baseline` na configuração) para versionar: os relatórios passam a listá-los como dívida conhecida aceita e o `--fail-on` só conta os novos. Rodar de novo acrescenta os achados novos e mantém os motivos escritos no arquivo; `--prune` remove as entradas que não batem mais. Veja [Aceitando os achados que já existem](#aceitando-os-achados-que-já-existem-baseline). |
| `dbsight init` | Cria um `dbsight.toml` inicial com todas as opções comentadas (`--force` sobrescreve). Veja [Configuração](#configuração-dbsighttoml). |
| `dbsight demo` | Cria um banco de exemplo com problemas plantados e abre o grafo dele. |

Opções comuns a `html`, `report`, `export` e `context` (`diff` também aceita todas, menos `--no-stats`):

| Opção | Descrição |
|---|---|
| `-s, --schema NOME` | Schema(s) a ler. Pode repetir. Padrão: o schema padrão da conexão (ex.: `public`). |
| `-x, --exclude GLOB` | Ignora tabelas e views pelo nome em bancos de dados e snapshots JSON, ex.: `-x 'django_*' -x 'tmp_*'`. Pode repetir. |
| `--ignore REGRA` | Não reporta uma regra, ex.: `--ignore hub-table`. Pode repetir. |
| `--no-stats` | Não coleta a contagem de linhas, os contadores de uso nem o tamanho em disco. |
| `--baseline ARQUIVO` | Achados aceitos como dívida conhecida (gravados pelo `dbsight baseline`): listados como aceitos, não contados. `--no-baseline` ignora o que está na configuração. |
| `--no-views` | Deixa views e materialized views de fora (elas são lidas por padrão). |
| `--config CAMINHO` | Lê as opções deste arquivo em vez do `dbsight.toml` / `pyproject.toml` mais próximo. |
| `--no-config` | Ignora qualquer arquivo de configuração. |

Layout do `report` (texto e Markdown; o JSON sempre traz todos os achados). O `diff` também
aceita `--explain`, `--min-severity` e `--fold/--no-fold`:

| Opção | Descrição |
|---|---|
| `--group-by severity\|rule\|table` | Lista os achados por severidade (padrão), por regra, ou por tabela (aí as regras são explicadas uma vez no fim). |
| `--top N` | Tamanho da lista "comece por aqui" (padrão 5, `0` esconde). Aparece quando o relatório tem mais achados que isso. |
| `--explain REGRA` | Explicação e SQL de correção só dessas regras, como um `-v` para parte do relatório. Pode repetir ou separar por vírgula; `all` = `-v`. |
| `--min-severity SEVERIDADE` | Esconde os achados menos graves. Eles continuam contados (`Hidden: 12 low · 3 info`), e o `--fail-on` continua vendo todos. |
| `--no-fold` | Lista cada achado separado (o layout antigo) em vez de um bloco por regra que dispara 2+ vezes. |

### Exemplos

```bash
# Vários schemas do PostgreSQL, sem as tabelas do framework
dbsight html postgresql://localhost/erp -s public -s faturamento -x 'django_*' -x 'auth_*'

# Relatório detalhado com os SQLs de correção, em Markdown para um PR ou wiki
dbsight report mysql+pymysql://root@localhost/loja -f markdown -o relatorio-banco.md

# Schema grande: só high e medium, por tabela, com o SQL dos índices faltando
dbsight report "$DATABASE_URL" --min-severity medium --group-by table --explain fk-without-index

# Tire um snapshot da produção uma vez e analise em qualquer lugar (sem conexão depois)
dbsight export "$PROD_READONLY_URL" -f schema -o prod-schema.json
dbsight html prod-schema.json --open

# Diagrama ER para a documentação (o GitHub renderiza Mermaid nativamente)
dbsight export app.db -f mermaid --no-columns > docs/schema.mmd

# Graphviz
dbsight export app.db -f dot | dot -Tsvg -o schema.svg

# Só as tabelas, sem views e materialized views
dbsight html "$DATABASE_URL" --no-views

# Perguntar a um assistente de IA sobre a parte de pedidos de um banco grande
dbsight context "$DATABASE_URL" --focus 'order*' --depth 1 | pbcopy   # xclip -sel clip no Linux

# O que esta migration mudou? (snapshot antes, banco depois)
dbsight export "$DATABASE_URL" -f schema -o antes.json
alembic upgrade head   # ou a sua ferramenta de migrations
dbsight diff antes.json "$DATABASE_URL" -v
```

## Configuração (dbsight.toml)

Guarde limites, achados ignorados e opções padrão junto com o projeto em vez de repetir
flags. `dbsight init` cria um arquivo inicial com todas as opções comentadas. O dbsight
procura `dbsight.toml`, ou uma seção `[tool.dbsight]` no `pyproject.toml`, do diretório atual
para cima (`dbsight.toml` ganha quando uma pasta tem os dois); `--config CAMINHO` aponta um
arquivo e `--no-config` ignora qualquer um.

```toml
# dbsight.toml (no pyproject.toml, use as mesmas chaves em [tool.dbsight])
schemas = ["public", "billing"]   # como -s
exclude = ["django_*", "tmp_*"]   # como -x
views = true                      # false = --no-views
stats = true                      # false = --no-stats
fail-on = "high"                  # report e diff
baseline = "dbsight-baseline.json"   # como --baseline; relativo a este arquivo
fail-on-stale = false             # como --fail-on-stale

[report]                          # layout dos relatórios em texto e Markdown
group-by = "severity"             # ou "rule", "table"
top = 5                           # lista "comece por aqui"; 0 esconde
explain = ["fk-without-index"]    # como --explain; ["all"] = sempre -v
min-severity = "low"              # esconde os achados info (continuam contados)
fold = true                       # false = --no-fold

[diff]
with-stats = false

[context]                         # dbsight context
depth = 1                         # saltos de relação em volta das tabelas do --focus
full = false                      # true = --full
max-tokens = 0                    # como --max-tokens; 0 = sem limite

[thresholds]
wide-table-columns = 40           # wide-table: mais colunas que isso
hub-min-degree = 8                # hub-table: pelo menos essa quantidade de relações
min-stats-days = 7                # unused-index, unread-table: dias de contadores necessários
small-table-rows = 1000           # fk-without-index vira low abaixo dessa quantidade de linhas
tiny-table-rows = 50              # unused-index ignora tabelas abaixo dessa quantidade de linhas
isolated-cluster-min-tables = 2   # isolated-cluster: ilhas pelo menos desse tamanho

[[ignore]]                        # sem "tables": a regra é ignorada em todo o schema
rule = "inferred-relation"

[[ignore]]
rule = "no-primary-key"
tables = ["audit_log", "staging.*"]   # globs no nome ou em schema.nome
reason = "log só de inserção, sem chave primária por design"

[[ignore]]
rule = "*"                        # todas as regras, só nessas tabelas
tables = ["legacy_*"]

[[ignore]]                        # exatamente um achado, pelo id que os relatórios mostram
id = "F-mpqt2"                    # ou ids = ["F-mpqt2", "F-7k2mq"]
reason = "mantido de propósito: a exportação mensal usa"   # obrigatório com id
```

- **A linha de comando sempre ganha**: `-s`, `--fail-on`, `--explain` e as outras opções de `[report]` e
  `[context]` substituem o valor do arquivo; `-x` e `--ignore` somam a ele. `dbsight demo` nunca lê arquivo de configuração.
- **Erro é erro, não silêncio**: chave desconhecida, regra que não existe ou valor do tipo errado
  param o dbsight com o arquivo, a chave e uma dica
  (`dbsight.toml: [thresholds] wide-table-colums: unknown key (did you mean wide-table-columns?)`).
- **Ignorado não é esquecido**: todo relatório diz o que foi escondido e por quê. O terminal mostra
  `Ignored: 3 findings hidden by dbsight.toml (2 inferred-relation, 1 no-primary-key)` (`-v` lista
  cada um com o motivo), o Markdown ganha uma seção recolhida "Ignored", o JSON um array `ignored`, o
  HTML uma lista em cinza "Ignored by configuration" abaixo dos problemas, e o `dbsight diff` conta os
  achados novos que um ignore escondeu. Achados escondidos com `--ignore` aparecem do mesmo jeito.
- **Por regra ou por id**: `rule` + `tables` esconde também os achados futuros daquela regra naquelas tabelas;
  `id` esconde um achado e mais nada (um problema novo na mesma tabela continua aparecendo). Os ids são os
  mesmos entre execuções, snapshots e leituras do banco vivo; os relatórios, o `dbsight context` e os detalhes
  do HTML mostram os ids, e o HTML tem um botão **Copy [[ignore]]** em cada achado. Um id que não bate mais com
  nada (o achado foi corrigido, ou a tabela ou as colunas mudaram) aparece como obsoleto (stale).
- O `dbsight diff` usa a mesma configuração nos dois lados, então um limite nunca transforma um achado
  antigo em novo.

## O grafo interativo

Clique em qualquer tabela para abrir os detalhes: problemas com SQL pronto para
copiar, colunas (`PK`, `FK` e `FK?` para inferidas), o que ela referencia, quem a
referencia e seus índices, com o tamanho em disco quando o banco informa. Cada problema mostra seu id
estável e um botão **Copy [[ignore]]** que copia uma entrada de `dbsight.toml` que esconde exatamente aquele
achado. Achados aceitos no [baseline](#aceitando-os-achados-que-já-existem-baseline) ou ignorados pela
configuração aparecem à parte, em cinza, na barra lateral e nos detalhes da tabela.

<img src="https://raw.githubusercontent.com/LdevM/dbsight/main/docs/images/table-details.png" alt="Painel de detalhes da tabela orders, listando um índice faltando, um tipo incompatível e um índice redundante, cada um com o SQL sugerido" width="100%">

As linhas tracejadas amarelas são **relações inferidas**: colunas que parecem
chave estrangeira mas não têm constraint. Aqui, `wishlists` parece órfã, mas suas
colunas apontam para `users` e `products`:

<img src="https://raw.githubusercontent.com/LdevM/dbsight/main/docs/images/inferred-relations.png" alt="A tabela wishlists ligada a users e products por linhas tracejadas, com sugestões para criar as chaves estrangeiras que faltam" width="100%">

Os hexágonos roxos são **views** (borda dupla indica **materialized view**), e as setas roxas
pontilhadas apontam para o que cada uma lê: tabelas e outras views. Os detalhes mostram a definição
SQL da view, o que ela lê e quais views a leem; os detalhes de uma tabela também listam as views que
a leem. Materialized views mostram ainda índices, linhas, tamanho em disco e leituras (PostgreSQL).

<img src="https://raw.githubusercontent.com/LdevM/dbsight/main/docs/images/views.png" alt="A view top_customers selecionada: ela lê a view order_totals, que lê orders, order_items e users; o painel de detalhes mostra a definição SQL" width="100%">

As dependências vêm do catálogo do próprio banco: `pg_depend` no PostgreSQL e
`information_schema.VIEW_TABLE_USAGE` no MySQL 8.0.13+. O SQLite não tem esse catálogo, então o
dbsight compila cada view numa cópia do schema em memória e pergunta ao SQLite quais tabelas ela lê.
Só as dependências diretas são desenhadas: uma view sobre outra view aponta para essa view, não para
as tabelas dela.

O que dá para fazer nele:

- **Buscar** com <kbd>/</kbd> e fechar painéis com <kbd>Esc</kbd>.
- **Layouts**: por força (padrão, agrupa os clusters), hierarquia, por número de conexões e grade.
- **Tamanho dos nós**: por conexões (padrão), tamanho em disco ou número de linhas (os dois em escala logarítmica, para uma tabela enorme não achatar as outras).
- **Filtros**: mostrar/esconder relações inferidas, tabelas órfãs e views, ou só tabelas com problemas.
- **Clicar num problema** na lateral destaca todas as tabelas envolvidas.
- **Problemas agrupados** por severidade (padrão), regra ou tabela, em grupos recolhíveis. Como no relatório do
  terminal, uma regra que dispara 2+ vezes numa severidade vira um grupo (passe o mouse para ver a explicação), e
  ◎ destaca todas as tabelas de um grupo.
- **Links diretos**: `dbsight.html#table=orders` abre com `orders` selecionada. Útil em tickets.
- **Exportar PNG** do grafo inteiro.

## O relatório no terminal

<img src="https://raw.githubusercontent.com/LdevM/dbsight/main/docs/images/terminal-report.png" alt="Saída do dbsight report no terminal: uma lista comece-por-aqui com cinco correções, depois os achados por severidade, com os repetidos agrupados numa linha por regra" width="720">

Feito para schemas grandes, onde uma regra pode disparar dezenas de vezes:

- **Achados repetidos são agrupados**: quando uma regra dispara 2+ vezes numa severidade, vira um bloco só.
  Sem `-v` é uma linha mais a lista de tabelas (`MEDIUM Foreign keys without an index (3)` seguido de
  `order_items(product_id), order_items(order_id), …`). Com `-v` a explicação vem uma vez, depois **um único
  script SQL** para copiar, cada correção terminando com o que é só dela
  (`CREATE INDEX … ("order_id");  -- F-mpqt2: references orders, ~14,000 rows`); achados sem correção viram uma lista
  do mesmo jeito. O Markdown faz o mesmo.
  `--no-fold` volta a uma entrada por achado.
- **Comece por aqui**: as primeiras correções a fazer, como sugestão: severidade mais alta primeiro, depois
  os achados com SQL de correção, depois as maiores tabelas (tamanho em disco, linhas, leituras). Correções
  que apagam algo (`DROP TABLE`, `DROP INDEX`) nunca entram ali, e no máximo 2 vêm da mesma regra.
- **Ids estáveis**: cada achado tem um id como `F-mpqt2`, o mesmo em toda execução enquanto o problema for o
  mesmo (ele vem da regra, da tabela e das colunas ou do índice, nunca das estatísticas). As linhas que mostram um
  achado trazem o id, as listas do `-v` mostram o de cada achado e o JSON tem o campo `id`. Use para citar um
  achado num ticket, num PR ou numa conversa com um assistente de IA.
- **Menos para ler quando você quiser**: `--min-severity medium` esconde o resto mas continua contando,
  `--explain fk-without-index` explica só essa regra, e `--group-by table` junta os achados de cada tabela
  (útil para entregar a lista a quem cuida delas).

```
  HIGH   Tables without a primary key (2)  no-primary-key
         audit_log, import_tmp
  MEDIUM Foreign keys without an index (3)  fk-without-index
         order_items(product_id), order_items(order_id), orders(shipping_address_id)
```

## Contexto para assistentes de IA

Quando você pergunta ao Claude, Cursor ou ChatGPT sobre o seu banco, o JSON completo é grande demais
(~160 mil tokens para 120 tabelas) e o relatório não tem o schema, então o assistente chuta colunas e
chaves, ou diz que uma tabela não é usada quando as estatísticas têm dois dias. O `dbsight context`
gera o que ele precisa, em Markdown compacto:

```bash
dbsight context "$DATABASE_URL" > db-context.md            # o banco inteiro
dbsight context prod-schema.json --focus orders --depth 2  # orders e tudo a até 2 relações de distância
```

- **Avisos primeiro**: quanto tempo os contadores de uso cobrem (ou que isso é desconhecido), se a contagem de
  linhas é estimada, as regras que não puderam rodar e por quê (`Not checked: unused-index … statistics cover only 2 days`),
  as regras que rodaram e não acharam nada (para o assistente não sugerir de novo), o que `-x`, `[[ignore]]` ou
  `--focus` deixaram de fora, os achados ignorados de propósito ou aceitos no baseline (com ids e motivos, para o
  assistente não trazê-los de volta sem você pedir), e o que o dbsight não enxerga (queries, código, valores das
  linhas, triggers, permissões).
- **Uma linha por tabela**: colunas com o tipo, `!` para NOT NULL, a chave primária, foreign keys (`→users.id`),
  relações inferidas (`~→users.id`), depois os outros índices (parciais, de expressão, com `INCLUDE` e gin/gist
  aparecem como tal), linhas, tamanho e leituras. As views dizem o que leem. O prefixo do schema principal
  (`public.`) fica de fora.
- **Achados por regra**, cada regra explicada uma vez, com o id estável e as correções num único script SQL (o id
  e o que é específico de cada correção num comentário no fim da linha). Achados info vêm sem explicação nem SQL.
- `--focus GLOB` (pode repetir) mantém essas tabelas ou views, as vizinhas a até `--depth N` relações, nas duas
  direções (padrão 1), e as views que as leem; o resto aparece só pelo nome, e os achados dele são contados.
- `--full` acrescenta defaults e comentários das colunas, `ON DELETE`, nomes e scans dos índices e o SQL das views.
- `--max-tokens N` encurta a saída para uns N tokens (caracteres ÷ 4): primeiro o SQL, depois os achados info,
  as explicações e os comentários, os tipos das colunas e, por último, as colunas das tabelas menos usadas, uma
  tabela por vez. Tabelas nunca somem, e os avisos dizem o que foi encurtado.

Num PostgreSQL de produção com 120 tabelas e 182 achados, o contexto inteiro tem uns 17 mil tokens
(11 mil para o schema), contra ~160 mil do relatório JSON.

```
- orders (5.2k rows, 548kB): id bigint PK, user_id integer! →users.id, shipping_address_id integer →addresses.id, status varchar(20)!, total numeric(12,2)!, created_at timestamp!
  idx: (user_id); (user_id, status)
- payments (5k rows, 424kB): id integer PK, order_id varchar(20)! →orders.id, method varchar(30)!, amount numeric(12,2)!, paid_at timestamp
  idx: (order_id)
```

Um exemplo de prompt:

```text
Abaixo está o schema do nosso PostgreSQL e os achados do dbsight, gerados pelo `dbsight context`.
Leia os Caveats primeiro e não suponha nada que eles digam ser desconhecido. Cite os achados pelo id.

1. Quais tabelas guardam o histórico de pagamentos de um cliente, e como elas se ligam?
2. Escreva uma query dos 10 clientes com mais pedidos no mês passado que use os índices existentes.
3. Quais três achados você corrigiria primeiro, e por quê?

<cole o db-context.md aqui>
```

A saída nunca contém a URL de conexão, o host, o usuário ou a senha, nem valor de nenhuma linha: só nomes,
tipos, chaves, índices, estatísticas e achados, como o HTML. Ainda assim é o seu schema, então compartilhe do
jeito que a sua empresa permite (alguns assistentes guardam as conversas para treino, a menos que você desative).

O texto gerado é em inglês, porque é lido pelo assistente, não por pessoas.

## O que o dbsight verifica

| Regra | Severidade | O que significa | Correção sugerida |
|---|---|---|---|
| `no-primary-key` | 🔴 alta | Tabela sem chave primária. Duplicatas, updates não confiáveis, quebra replicação lógica e ORMs. | `ADD PRIMARY KEY` (um conjunto único NOT NULL ou um `id` NOT NULL quando serve, senão uma nova coluna `id` substituta) |
| `orphan-table` | 🔴 alta → 🟡 baixa | Nenhuma FK entrando ou saindo, e nenhuma view a lê. **Alta** se também está vazia (provavelmente morta), **média** se tem dados ou está vazia mas em uso (no PostgreSQL o dbsight lê `pg_stat_user_tables`, então uma tabela de fila não é chamada de morta), **baixa** se as colunas sugerem relações (veja `inferred-relation`). | `DROP TABLE` (vazias e sem uso), depois de conferir |
| `fk-without-index` | 🟠 média (🟡 baixa abaixo de 1.000 linhas) | Colunas da FK sem índice: JOIN lento e varredura completa a cada `DELETE` na tabela pai. Índices parciais só contam quando apenas excluem `NULL`; um que pula outras linhas (soft delete) é citado, e a correção o substitui se nunca foi usado. | `CREATE INDEX` |
| `inferred-relation` | 🟠 média | `user_id` aponta para `users` pelo nome, mas não existe constraint. Registros órfãos se acumulam em silêncio. | `ADD CONSTRAINT ... FOREIGN KEY` |
| `fk-type-mismatch` | 🟠 média | Os dois lados da relação têm tipos diferentes (`INTEGER` → `BIGINT`, `VARCHAR` → `BIGINT`). Cast implícito, índice não usado, overflow. | `ALTER COLUMN ... TYPE` |
| `redundant-index` | 🟡 baixa | Índice duplicado ou prefixo à esquerda de outro. Gasta disco e deixa a escrita mais lenta à toa. Índices parciais, de expressão, com `INCLUDE` e não-btree (GIN, GiST...) são comparados com cuidado, para não gerar alarme falso. Diz quanto espaço removê-lo libera. | `DROP INDEX` |
| `unused-index` | 🟡 baixa | PostgreSQL: índice que nunca foi usado desde o último reset das estatísticas, numa tabela que é lida. Índices de constraints, o único índice de uma foreign key e os redundantes são ignorados, tabelas com menos de 50 linhas também (`tiny-table-rows`), a menos que o índice ocupe 1 MB ou mais, e nada é reportado enquanto os contadores têm menos de 7 dias. Réplicas de leitura têm contadores próprios: confira-as antes. Diz quanto espaço removê-lo libera. | `DROP INDEX CONCURRENTLY` |
| `circular-dependency` | 🟡 baixa | Tabelas que se referenciam em ciclo; insert, delete e restore exigem cuidado. | — |
| `unread-table` | 🟡 baixa / 🔵 info | PostgreSQL: tabela nunca lida desde o último reset das estatísticas. **Baixa** se tem linhas que ninguém lê nem escreve, **info** se só recebe escritas (o esperado para logs de auditoria e outboxes). Mesmo mínimo de 7 dias. Informa o tamanho da tabela. | — |
| `unread-materialized-view` | 🔵 info | PostgreSQL: materialized view nunca lida desde o último reset das estatísticas, enquanto cada refresh continua recalculando ela. Ignorada quando outra view a lê. Mesmo mínimo de 7 dias. Informa o tamanho. | `DROP MATERIALIZED VIEW`, depois de conferir |
| `matview-without-unique-index` | 🟡 baixa | PostgreSQL: materialized view sem índice único sobre colunas simples cobrindo todas as linhas. `REFRESH MATERIALIZED VIEW CONCURRENTLY` é impossível, então todo refresh toma um lock `ACCESS EXCLUSIVE` e bloqueia leituras. Índices parciais e de expressão não contam. Views que ninguém lê ficam com a `unread-materialized-view`. | `CREATE UNIQUE INDEX` |
| `wide-table` | 🟡 baixa | Mais de 40 colunas. Linhas e páginas de cache mais pesadas. | Separar numa tabela 1:1 |
| `isolated-cluster` | 🔵 info | Grupo de tabelas ligadas entre si mas não ao modelo principal. | — |
| `hub-table` | 🔵 info | Tabela com 8+ relações. A performance e os locks dela afetam tudo. | — |
| `empty-table` | 🔵 info | Tabela conectada mas sem nenhuma linha. | — |

No PostgreSQL, `unread-table` conta as leituras de todas as partições. A regra `unused-index` soma
as varreduras dos índices vinculados e só aponta o índice pai. A correção é um `DROP INDEX` simples, que bloqueia
a tabela enquanto roda: o PostgreSQL não permite `DROP INDEX CONCURRENTLY` em índices particionados.

As regras de tabela (chave primária, índice de FK, índice sem uso...) nunca se aplicam a views: elas não
têm chaves próprias, e o índice único de uma materialized view pode existir só para permitir
`REFRESH MATERIALIZED VIEW CONCURRENTLY`.

O SQL sugerido é escrito para o seu dialeto (aspas, `DROP INDEX ... ON` no MySQL
etc.). **Sempre revise antes de executar**, principalmente em tabelas grandes: no
PostgreSQL, prefira `CREATE INDEX CONCURRENTLY` em produção.

## Usando no CI

Pegue os problemas no pull request, antes de chegarem em produção. Exemplo para
GitHub Actions rodando suas migrations num banco descartável:

```yaml
- name: Verificar schema do banco
  run: |
    pip install "dbsight[postgres]"
    dbsight report "$DATABASE_URL" --fail-on high -v
    dbsight html "$DATABASE_URL" -o dbsight.html
- uses: actions/upload-artifact@v4
  with:
    name: dbsight
    path: dbsight.html
```

`--fail-on` aceita `high`, `medium`, `low` ou `info`. Para regras ou tabelas que não fazem
sentido no seu projeto, versione um [`dbsight.toml`](#configuração-dbsighttoml) com entradas
`[[ignore]]` (e um `reason`), ou use `--ignore REGRA`.

### Aceitando os achados que já existem (baseline)

Num banco que já tem uns anos, a maioria dos achados é antiga e conhecida: o `--fail-on` quebraria todo
build por problemas que ninguém mexeu. Aceite o estado de hoje uma vez, versione o arquivo, e o CI só se
importa com o que é novo:

```bash
dbsight baseline "$DATABASE_URL"        # grava dbsight-baseline.json: faça commit dele
echo 'baseline = "dbsight-baseline.json"' >> dbsight.toml
```

```yaml
- name: Verificar schema do banco
  run: |
    pip install "dbsight[postgres]"
    dbsight report "$DATABASE_URL" --fail-on high --fail-on-stale -v   # lê o baseline do dbsight.toml
```

- **Aceito, não escondido**: os achados do baseline aparecem à parte, como os ignorados
  (`Accepted: 150 findings as known debt in dbsight-baseline.json (40 fk-without-index, …)`, uma seção
  recolhida no Markdown, `accepted` no JSON, um grupo "Accepted" no HTML, uma linha no `dbsight context` para o
  assistente não trazê-los de volta). O `--fail-on` nunca os conta.
- **Piorou, conta como novo**: um achado aceito como `low` que vira `medium` (uma tabela que passou de
  `small-table-rows`) volta a ser reportado, marcado com `was low in the baseline`. Algumas severidades
  dependem da contagem de linhas (uma tabela isolada e vazia é `high`), então grave o baseline do mesmo tipo
  de banco que o CI confere: do banco do CI para o CI, da produção para relatórios da produção.
- **A dívida diminui**: quando uma correção elimina um achado aceito, a entrada dele fica **obsoleta** (stale) e
  todo relatório avisa. `--fail-on-stale` (ou `fail-on-stale = true`) quebra o CI até alguém rodar
  `dbsight baseline --prune` e versionar o arquivo menor. Entradas que a execução não consegue conferir (regras
  de uso sem estatísticas, tabelas excluídas com `-x`, schemas não lidos) nunca são chamadas de obsoletas.
- **Legível no review**: uma entrada por achado com id, regra, severidade, tabela e assunto, em ordem, sem
  contagem de linhas nem datas, então o arquivo só muda quando os achados mudam (e sai igual de um snapshot e
  do banco vivo). Acrescente um `"reason"` à mão em qualquer entrada; o `dbsight baseline` mantém.
- **Ignorar por id ou baseline?** `[[ignore]]` com `id` diz "isto está certo assim, por design" e exige um
  motivo. O baseline diz "isto é dívida que conhecemos e pretendemos corrigir".
- `dbsight diff --baseline ARQUIVO` lista como aceitos, e não como novos, os achados novos que o baseline já aceita.

### Revisando migrations (diff de schema)

`dbsight report --fail-on` julga o schema inteiro, então um banco antigo com problemas
conhecidos quebra todo build. `dbsight diff` julga só **o que o pull request mudou**:
mantenha um snapshot do schema no repositório, rode as migrations num banco descartável
e compare.

```yaml
- name: Diff do schema
  env:
    GH_TOKEN: ${{ github.token }}  # o job precisa de "permissions: pull-requests: write"
  run: |
    pip install "dbsight[postgres]"
    dbsight diff schema.json "$DATABASE_URL" -f markdown -o dbsight-diff.md --fail-on high \
      || status=$?
    gh pr comment ${{ github.event.pull_request.number }} --body-file dbsight-diff.md
    exit ${status:-0}
```

Atualize o snapshot junto com cada migration (`dbsight export "$DATABASE_URL" -f schema -o schema.json`).
Um comentário fica assim:

```
## dbsight: schema diff

`schema.json` → `postgresql:app`

| Tables added | Tables removed | Tables changed | New findings | Resolved findings |
|---:|---:|---:|---:|---:|
| 1 | 0 | 1 | 1 | 0 |

### Schema changes

- ➕ table `invoices` added (3 columns, 1 foreign key)
- ✏️ table `users`
  - ➕ column `phone` VARCHAR(20)

### New findings (1): 🟠 1 medium
(cada um recolhido, com a explicação e o SQL de correção; uma regra que
 dispara 2+ vezes vira um bloco com um único script SQL)
```

Como a comparação funciona:

- **Tabelas e colunas** são casadas pelo nome: uma coluna renomeada aparece como removida + adicionada
  (adivinhar renomeações erraria demais). Tipos são comparados ignorando maiúsculas e espaços.
- **Foreign keys e índices** são casados pelo que fazem (colunas, tabela referenciada, unicidade,
  `WHERE`, método, `INCLUDE`), então uma constraint renomeada aparece como renomeação, não como remoção
  mais criação.
- **Achados** são casados por regra, severidade, tabela e título, ignorando números fora de
  identificadores (um hub que passa de 8 para 9 relações não é um achado novo). `--fail-on` só conta
  achados novos.
- **Estatísticas ficam de fora** por padrão: contagem de linhas, contadores de uso e tamanhos seguem o
  tráfego, não as migrations, e um banco de CI recém-migrado está sempre vazio. Por isso `unused-index`,
  `unread-table` e `empty-table` não são comparados, e severidades que dependem da contagem de linhas usam
  o valor padrão. `--with-stats` (ou `with-stats = true` em `[diff]` no `dbsight.toml`) mantém tudo isso.
- **Views** são casadas pelo nome: adicionadas, removidas, ou alteradas quando a definição (ignorando
  espaços) ou o tipo (view ↔ materialized view) mudou; `-v` mostra o diff da definição. Quando um dos
  lados não tem informação de views (snapshot de um dbsight mais antigo, ou `--no-views`), as views ficam
  de fora dos dois lados e um aviso explica.
- `--exclude` filtra os snapshots também, então os dois lados são filtrados igual. O diff identifica cada
  lado pelo nome do arquivo ou por `dialeto:banco`, nunca pela URL, então é seguro publicar.

## Privacidade e segurança

- O dbsight **lê apenas metadados** do catálogo do banco (tabelas, colunas, chaves,
  índices). Ele não lê as suas linhas. A contagem de linhas vem das estatísticas do
  catálogo no PostgreSQL e no MySQL (mais os contadores de uso de `pg_stat_user_tables` e
  `pg_stat_user_indexes` no PostgreSQL); no SQLite ele roda `COUNT(*)`. O tamanho em disco vem de
  `pg_total_relation_size`, `pg_indexes_size` e `pg_relation_size` no PostgreSQL, de
  `information_schema.TABLES` e `mysql.innodb_index_stats` no MySQL (sem `SELECT` nessa tabela, o
  tamanho dos índices fica de fora e o dbsight mostra um aviso explicando) e da tabela `dbstat` no
  SQLite (tamanho das páginas, não o conteúdo das linhas). Use `--no-stats` para pular tudo isso.
- As definições das views vêm do catálogo (`pg_get_viewdef`, `information_schema.VIEWS`,
  `sqlite_master`). Para descobrir o que uma view do SQLite lê, o dbsight a compila num banco separado em
  memória, com as mesmas tabelas e nenhuma linha; a view nunca é executada sobre os seus dados.
- Ele **nunca escreve no banco, e garante isso**: no PostgreSQL toda transação começa com
  `SET TRANSACTION READ ONLY` (poolers de conexão como Supavisor e PgBouncer descartam configurações de sessão como
  `default_transaction_read_only`, mas essa eles mantêm), no MySQL e no MariaDB a sessão fica
  `READ ONLY`, e o SQLite roda com `PRAGMA query_only`. Se não dá para confirmar que a conexão é somente leitura,
  o dbsight para em vez de seguir. Uma URL SQLite que aponta para um arquivo inexistente é um erro, não um banco
  novo vazio. SQL Server, Oracle e outros bancos dependem das suas permissões: neles, e como boa prática em
  qualquer banco, use um **usuário somente leitura**.
- O HTML e o `dbsight context` contêm o seu **schema** (nomes, tipos, comentários, estatísticas), mas nenhum
  dado, e nunca a URL de conexão nem credenciais. Trate como qualquer documento interno.
- Tudo roda localmente. Nada é enviado para lugar nenhum, e o HTML não faz requisições externas.

## Limitações

- Triggers, funções e limites das partições ainda não são analisados. As dependências de views não são lidas no
  MariaDB, no MySQL antes do 8.0.13, no SQL Server nem no Oracle: nesses bancos as views aparecem sem
  ligações (e o dbsight mostra um aviso).
- Relações inferidas são uma heurística baseada em nomes (`<nome>_id` / `<nome>Id` → `<nome>`, `<nome>s`, `<nome>es`, `<nome>ies`).
  Podem deixar passar ou (raramente) errar; por isso aparecem separadas.
- Schemas muito grandes (1000+ tabelas) funcionam, mas o layout por força fica lento:
  use `-s` / `-x` para focar numa parte, ou o layout em grade.

## Roadmap

Ideias onde ajuda é muito bem-vinda, veja o [CONTRIBUTING.md](https://github.com/LdevM/dbsight/blob/main/CONTRIBUTING.md):

- [x] Usar estatísticas reais de uso (`pg_stat_user_tables`, `pg_stat_user_indexes`) para achar **índices não usados e tabelas nunca lidas**
- [x] Tamanho das tabelas em disco e tamanho do nó pelo tamanho
- [x] Diff entre dois snapshots ("o que mudou nesta migration?")
- [x] Views e materialized views como nós do grafo
- [x] Arquivo de configuração (`dbsight.toml`) para limites e regras ignoradas
- [x] **Relatórios que escalam para schemas grandes**: `report --group-by rule|table`, achados repetidos
  agrupados num bloco só (uma explicação e depois a lista de correções), uma lista "comece por aqui" de
  correções, `--explain REGRA` e `--min-severity`
- [x] **Contexto para assistentes de IA** (`dbsight context`): um resumo compacto em Markdown para colar no
  Claude, Cursor, ChatGPT e afins: uma linha por tabela (colunas, chaves, linhas, tamanho), achados sem
  repetição com ids estáveis (`F-mpqt2`) e o SQL de correção, mais os avisos que evitam conclusões erradas (idade
  das estatísticas, notas, o que o dbsight já descartou). `--focus TABELA --depth N` manda só parte de um banco grande
- [x] **Ignorar achados pelo id + arquivo de baseline**: `[[ignore]] id = "F-mpqt2"` com um motivo, e
  `dbsight baseline` para aceitar os achados atuais como dívida conhecida, assim o `--fail-on` só conta os novos;
  entradas obsoletas são avisadas (`--fail-on-stale`, `dbsight baseline --prune`)
- [ ] **Regras mais precisas** (da comparação do dbsight com uma auditoria em SQL puro de um banco de
  produção): `fk-without-index` menos ruidoso (tamanho e atividade da tabela pai, colunas de auditoria como `*_by`)
  e um `orphan-table` mais brando para tabelas isoladas em uso ativo
- [x] **Somente leitura garantido**: toda transação `READ ONLY` no PostgreSQL (os poolers de conexão descartam
  `default_transaction_read_only`), sessão `READ ONLY` no MySQL/MariaDB, `PRAGMA query_only` no SQLite; o dbsight
  para se não consegue confirmar
- [ ] **Imagem Docker** publicada a cada release (o `Dockerfile` já está pronto)
- [ ] **Supabase**: conectar com a connection string do projeto (direta ou pooler), tratar os schemas
  internos (`auth`, `storage`, `realtime`...), mostrar as políticas de Row Level Security nos detalhes da tabela
  e inferir ligações de `user_id` / `*_by` com `auth.users` ou `profiles`
- [ ] **Functions, procedures e triggers**: listar, ligar às tabelas que elas usam e mostrar número de
  chamadas e tempo (`pg_stat_user_functions`)
- [ ] **Supabase Edge Functions**: inventário e estatísticas de invocações/erros pela Management API do Supabase
- [ ] **Análises de segurança**: tabelas expostas sem Row Level Security, funções `SECURITY DEFINER` sem
  `search_path` fixo, permissões amplas para `PUBLIC`/`anon`, colunas que parecem segredos em texto puro
- [ ] **Saúde das tabelas**: linhas mortas e inchaço (tabelas, índices, TOAST), tabelas que nunca passaram
  por VACUUM ou ANALYZE, updates que não podem ser HOT porque mudam uma coluna indexada, tabelas lidas
  sempre por varredura completa
- [ ] **Carga de queries** (`pg_stat_statements`): queries mais lentas e tempo gasto por tabela, ligados ao
  grafo, e sugestões de índice para filtros e ordenações que não são chaves estrangeiras
- [ ] **Desempenho de RLS e Realtime no Supabase**: políticas que chamam `auth.uid()` ou uma função a cada
  linha, funções de política que varrem outras tabelas, tabelas publicadas no Realtime com `REPLICA IDENTITY FULL`
- [ ] **Simular uma migration** (`dbsight simulate migration.sql`): aplicar numa cópia descartável do banco, só com a
  estrutura, nunca no banco real, e mostrar o que muda no grafo e quais achados ela cria ou resolve, antes de rodar
- [ ] **Servidor MCP**: deixar agentes de IA consultarem diretamente o schema, os achados e as dependências das views

## Uso de IA

O dbsight é desenvolvido com auxílio de IA ([Claude](https://claude.com), da Anthropic), e os commits
feitos com ela levam a linha `Co-Authored-By: Claude`. Toda mudança é revisada por um mantenedor e
coberta pelos testes e pelo CI, incluindo execuções contra servidores PostgreSQL e MySQL reais.
As regras foram conferidas num banco de produção real: foi assim que encontramos e corrigimos falsos
positivos com índices parciais e de expressão.

Contribuições feitas com ajuda de IA também são bem-vindas, desde que você tenha revisado, rodado e
entendido o que está enviando (veja o [CONTRIBUTING.md](https://github.com/LdevM/dbsight/blob/main/CONTRIBUTING.md#ai-assisted-contributions)).

## Como contribuir

Contribuições de qualquer tamanho são bem-vindas: novas regras, suporte e correções
para outros bancos, melhorias na interface, traduções, documentação. Comece pelo
[CONTRIBUTING.md](https://github.com/LdevM/dbsight/blob/main/CONTRIBUTING.md); adicionar uma regra é uma função e um teste.

### Contribuidores

Obrigado a todos que já contribuíram com o dbsight:

- [@flaviomartil](https://github.com/flaviomartil): quando tabelas e índices foram usados pela última vez, no PostgreSQL 16+ ([#16](https://github.com/LdevM/dbsight/pull/16)); a regra `matview-without-unique-index` ([#15](https://github.com/LdevM/dbsight/pull/15)); correções executáveis no `no-primary-key` ([#35](https://github.com/LdevM/dbsight/pull/35))
- [@Beehtrix](https://github.com/Beehtrix): sem `matview-without-unique-index` em views que ninguém lê ([#40](https://github.com/LdevM/dbsight/pull/40)); sem `unused-index` em tabelas minúsculas ([#41](https://github.com/LdevM/dbsight/pull/41)); o `Dockerfile` ([#42](https://github.com/LdevM/dbsight/pull/42), [#43](https://github.com/LdevM/dbsight/pull/43))
- [@jbowra](https://github.com/jbowra): `-x` também vale para snapshots JSON ([#48](https://github.com/LdevM/dbsight/pull/48))
- [@qwq1231608](https://github.com/qwq1231608): uso de tabelas e índices particionados no PostgreSQL ([#49](https://github.com/LdevM/dbsight/pull/49))

## Licença

[MIT](https://github.com/LdevM/dbsight/blob/main/LICENSE). O HTML gerado embute o [Cytoscape.js](https://js.cytoscape.org/) e o
[fCoSE](https://github.com/iVis-at-Bilkent/cytoscape.js-fcose), também MIT
([avisos](https://github.com/LdevM/dbsight/blob/main/src/dbsight/static/vendor/THIRD_PARTY_LICENSES.md)).
