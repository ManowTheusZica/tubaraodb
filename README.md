# 🦈 TubarãoDB

Banco de dados relacional escrito do zero em Python, sem SQLite, sem ORM e sem biblioteca de armazenamento.
Paginação própria em disco com checksum, write-ahead log com recuperação depois de queda, páginas com
diretório de slots, árvore B+ com rebalanceamento, parser SQL por descida recursiva, transações com
`BEGIN/COMMIT/ROLLBACK`, índices secundários, `JOIN`, `GROUP BY`, subconsulta, `UNION`,
`ALTER TABLE`, chave estrangeira, `EXPLAIN`, funções de janela, índice de trigrama,
snapshot de leitura e `VACUUM`.

Não é um wrapper. `sqlite3` só aparece no benchmark, como régua.

![console do TubarãoDB](docs/console.png)

![como funciona](docs/arquitetura.png)

```
CREATE TABLE contas (id INT PRIMARY KEY, nome TEXT, saldo REAL, ativo BOOL);
INSERT INTO contas VALUES (1, 'Ana', 1250.50, true);
BEGIN;
  UPDATE contas SET saldo = saldo + 100 WHERE id = 1;
COMMIT;

SELECT ativo, COUNT(*) AS q, SUM(saldo) AS total
FROM contas GROUP BY ativo HAVING COUNT(*) > 1 ORDER BY total DESC;
```


**Site:** https://manowtheuszica.github.io/tubaraodb/ — a página estática abre o console
e conecta no motor quando encontra um servidor vivo (`/health`); sem servidor, ela avisa
e mostra como rodar em 30 segundos.

## Status

| | |
|---|---|
| versão | 0.9.0 |
| testes | 193 passando |
| cobertura | 87% |
| linhas de código | ~3.320 (motor + parser + servidor) |
| Python | 3.9+ (testado em 3.11, 3.12, 3.13 e 3.14) |
| dependências | nenhuma (só stdlib); pytest/coverage apenas para desenvolvimento |

## O que ele faz

| recurso | detalhe |
|---|---|
| transações | `BEGIN`, `COMMIT`, `ROLLBACK` — mudanças só existem no disco depois do commit |
| índices | `CREATE [UNIQUE] INDEX ... ON t (coluna)`, em `INT`, `REAL`, `TEXT` e `BOOL` |
| plano | predicado `coluna = literal` (ou faixa) vira busca de índice; `LIKE 'prefixo%'` também |
| junções | `INNER JOIN` e `LEFT JOIN` com `ON`, nested loop |
| agregação | `COUNT`, `SUM`, `AVG`, `MIN`, `MAX`, com `DISTINCT` e `GROUP BY` |
| filtro de grupo | `HAVING` com agregados |
| ordenação | `ORDER BY` múltiplo, por coluna ou por alias de saída |
| `LIKE` | `%` e `_`, **sem diferenciar maiúscula** |
| concorrência | trava exclusiva de arquivo (`flock`): o segundo processo recebe erro em vez de corromper |
| subconsulta | `IN (SELECT ...)`, `EXISTS`, `NOT EXISTS` e subconsulta escalar, inclusive correlacionada |
| união | `UNION` (remove repetido) e `UNION ALL` |
| alteração | `ALTER TABLE ADD COLUMN ... DEFAULT`, `DROP COLUMN`, `RENAME TO` e `RENAME COLUMN ... TO` |
| integridade | `DEFAULT`, `NOT NULL` e `FOREIGN KEY ... REFERENCES` (barra órfão e `DELETE` do pai) |
| plano | `EXPLAIN` devolve passo, acesso (SCAN / INDEX SEEK / INDEX RANGE), índice usado e linhas |
| concorrência de leitura | `Database(..., somente_leitura=True)` usa trava compartilhada: vários leitores, um escritor |
| snapshot | `BEGIN SNAPSHOT` congela as páginas comprimidas em memória (zlib) e **não bloqueia escritor** (retrato otimista por LSN) |
| janelas | `ROW_NUMBER`, `RANK`, `DENSE_RANK`, `LAG`, `LEAD` e agregados com `OVER (PARTITION BY ... ORDER BY ...)` |
| `LIKE` no meio | `USING TRIGRAM` poda por 3 letras (`'%nan%'`) e `USING BIGRAM` por 2 (`'%na%'`): deixa de varrer |
| espaço | free list no cabeçalho: `DROP TABLE`/`DROP INDEX` devolvem páginas, que a próxima alocação reusa |
| espaço (2) | `VACUUM` reescreve o arquivo só com páginas vivas e some com coluna removida |
| `ALTER` barato | `ADD COLUMN` e `RENAME` mexem só no catálogo; `DROP COLUMN` regrava a tabela sem a coluna, devolve as páginas e compacta o arquivo |
| scan | `SELECT *` sem filtro e `COUNT(*)` têm caminho rápido (COUNT não decodifica linha) |
| catálogo | JSON encadeado em N páginas — 300 tabelas passam de 4 KB sem drama |
| recuperação | `kill -9` no meio da escrita, WAL reaplicado no próximo `open` |

## Números medidos

2000 linhas inseridas no mesmo notebook, um commit por linha (`fsync` ligado nos dois lados):

| operação | TubarãoDB | SQLite (WAL, synchronous=FULL) |
|---|---|---|
| inserção (1 commit/linha) | 290 linhas/s | 1.119 linhas/s |
| busca por chave (p50) | **0,16 ms** | 0,01 ms |
| faixa de 50 linhas | 0,94 ms | 0,09 ms |
| update de 100 linhas | 137 ms | 1,2 ms |
| delete de 100 linhas | 42 ms | 0,6 ms |
| arquivo | 188 KB | 52 KB |

Leitura honesta: em throughput bruto o SQLite ganha em tudo, e era esperado — anos de otimização em C
contra algumas semanas de Python. O que o número mostra é que a **busca por chave é O(altura da árvore)**:
0,08 ms com 2000 linhas e 0,09 ms com 5000. O B+tree funciona, não degrada com o tamanho da tabela.
A inserção caiu de 328 para 290 linhas/s quando os índices secundários entraram — é o preço de manter
cada índice em dia a cada escrita. Reproduza com `python bench/bench.py 2000`.

### Onde ele ganha: busca por substring

`LIKE '%texto%'` é o ponto cego de quem só indexa prefixo: o SQLite varre a tabela inteira.
Os índices `TRIGRAM` (3 letras) e `BIGRAM` (2 letras) podam candidatos antes do heap, então
consultas seletivas deixam de custar uma varredura. Com 8.000 linhas e um termo no meio do texto:

| consulta | TubarãoDB | SQLite | razão |
|---|---:|---:|---:|
| `LIKE '%termo%'` — 40 linhas de resultado | 0,28 ms | 0,90 ms | **3,2× mais rápido** |
| `LIKE '%termo%'` — nenhum resultado | 0,05 ms | 0,90 ms | **18× mais rápido** |
| `LIKE '%ou%'` — duas letras (índice BIGRAM) | 0,41 ms | 0,94 ms | **2,3× mais rápido** |

Reproduza com `python bench/bench_trigram.py 8000` (mediana com cache quente; a carga inicial
leva ~2 min porque cada escrita mantém os dois índices). A leitura honesta: o índice ganha quando
**poda** — 40 linhas saem em 0,28 ms contra 0,90 ms do SQLite, e par de duas letras em 0,41 ms
contra 0,94 ms. Quando o par é comum (200+ linhas) fica empate técnico: aí o custo já não é
buscar, é decodificar linha em Python — terreno em que o C do SQLite é imbatível.

## Como funciona

```
SQL
 └─ parser.py        tokenizer + descida recursiva → AST em dicionário
     └─ engine.py    plano (índice? varredura?), transação, executa — AST e árvores em cache
         ├─ btree.py     B+tree em disco: split, borrow, merge, chave por tipo
         ├─ chaves.py    codifica INT/REAL/TEXT/BOOL em bytes que ordenam certo
         ├─ heap.py      slotted pages, rid = (página << 16) | slot
         │    └─ rowcodec.py   linha em binário com tag por coluna
         └─ wal.py       imagens de página + marcador de commit + fsync
              └─ pager.py  páginas de 4096 bytes, CRC32 por página, cache LRU de 2048 paginas (8 MB)
```

Caminho de um `INSERT`:

1. o executor conforma os tipos e checa **todos** os índices únicos;
2. a linha vira binário e é gravada na última página com espaço (ou numa nova);
3. o rid físico entra na chave primária e em cada índice secundário, como `valor + rid`;
4. no commit, todas as páginas sujas viram registros no WAL **e só então** um marcador de COMMIT;
5. `fsync` no WAL, páginas copiadas para o arquivo do banco, `fsync`, WAL truncado.

Se a máquina morrer entre 4 e 5, o próximo `open` reaplica o lote. Se morrer no meio de 4, o marcador não
existe e o lote inteiro é descartado — nunca fica meio comando.

## Transações

`BEGIN` apenas marca o início: nada é escrito no arquivo enquanto a transação está aberta. As alterações
ficam nas páginas em memória até o `COMMIT`.

`ROLLBACK` **descarta a memória** e devolve o contador de páginas ao valor anterior. Não existe undo log
porque não há nada no disco para desfazer — o que não commitou nunca saiu da RAM. Uma queda no meio de um
`ROLLBACK` é, portanto, inofensiva: o disco ainda tem exatamente o estado do último commit.

```
BEGIN;
INSERT INTO t VALUES (1, 'a');
ROLLBACK;
SELECT * FROM t;  -- vazio
```

## Índices

A chave física da árvore é `valor + rid`: sem o rid, dois registros com o mesmo saldo seriam a mesma
chave e remover um apagaria o outro. Com o sufixo, toda chave é única e buscar por valor é varredura de
prefixo no B+tree (que atravessa as folhas encadeadas enquanto o valor repetir).

O índice não é fonte da verdade: se ele sumir, os dados continuam no heap. Criar índice em tabela que já
tem dados varre o heap e popula a árvore na hora.

## Recuperação de queda

`tests/test_crash.py` sobe um processo que insere em loop e mata com `SIGKILL` (6 vezes, em tempos
aleatórios). Depois reabre e verifica:

- nenhuma página com checksum quebrado;
- nenhum id com buraco no meio;
- nenhuma linha com conteúdo truncado.

Também existe o teste do caso pior: forçar o disco a falhar **depois** do `fsync` do WAL e antes da cópia
para o arquivo do banco. O dado tem que sobreviver, porque o WAL já commitou.

## SQL suportado

```sql
CREATE TABLE [IF NOT EXISTS] t (
  id INT PRIMARY KEY,
  nome TEXT NOT NULL,
  saldo REAL DEFAULT 0,
  depto_id INT,
  FOREIGN KEY (depto_id) REFERENCES depto (id)
)
ALTER TABLE t ADD [COLUMN] nivel INT [DEFAULT 1] [NOT NULL]
ALTER TABLE t DROP [COLUMN] nivel
ALTER TABLE t RENAME TO outro
ALTER TABLE t RENAME [COLUMN] nome TO nome_completo
CREATE [UNIQUE] INDEX [IF NOT EXISTS] ix ON t (coluna)
CREATE INDEX ix ON t USING TRIGRAM (coluna)   -- busca no meio do texto, 3+ letras
CREATE INDEX ix ON t USING BIGRAM (coluna)    -- busca no meio do texto, 2 letras
DROP INDEX [IF EXISTS] ix
DROP TABLE [IF EXISTS] t

BEGIN | COMMIT | ROLLBACK
BEGIN SNAPSHOT          -- leitura congelada, escritor bloqueado enquanto aberto
COMMIT                  -- encerra o snapshot
VACUUM
EXPLAIN SELECT ...

INSERT INTO t [(col, ...)] VALUES (...), (...)
SELECT itens FROM t [alias]
  [ [INNER] JOIN t2 [alias] ON expr | LEFT JOIN t2 [alias] ON expr ]
  [WHERE expr]
  [GROUP BY item, ...]
  [HAVING expr]
  [ORDER BY col|alias [ASC|DESC], ...]
  [LIMIT n] [OFFSET n]
UNION [ALL] SELECT ... [ORDER BY ...] [LIMIT n]
UPDATE t SET col = valor, ... [WHERE expr]
DELETE FROM t [WHERE expr]
```

Itens do `SELECT`: coluna (com ou sem alias de tabela), literal, `COUNT(*)`, `COUNT(DISTINCT col)`,
`SUM`, `AVG`, `MIN`, `MAX`, tudo com `AS apelido` opcional. `*` expande as colunas das tabelas do `FROM`
e dos `JOIN`.

Funções de janela em qualquer item do `SELECT`: `ROW_NUMBER()`, `RANK()`, `DENSE_RANK()`,
`LAG(col)`, `LEAD(col)` e `COUNT/SUM/AVG/MIN/MAX` com `OVER (...)`, `PARTITION BY` e `ORDER BY`.

Em `WHERE`: `= <> != < > <= >=`, `AND`, `OR`, `NOT`, parênteses, `LIKE` (`%` e `_`), `IN (...)`,
`NOT IN`, `IS [NOT] NULL`, aritmética (`+ - * /`), subconsulta (`IN`, `EXISTS`, escalar) e comparação
entre colunas — inclusive coluna da consulta de fora, quando a subconsulta é correlacionada.
Erro de sintaxe carrega a posição e o trecho.

## Rodando

```bash
pip install -e ".[dev]"

python -m tubaraodb banco.db          # REPL: SQL terminado em ;
python -m tubaraodb.server banco.db   # API + playground em http://127.0.0.1:8000
pytest --cov=tubaraodb                # 201 testes
python bench/bench.py 2000            # benchmark contra o sqlite3
python bench/bench_trigram.py 8000    # busca por substring (onde o TRIGRAM ganha)
python bench/bench_join.py 1000       # hash join contra nested loop
python bench/bench_commit.py          # custo de commit contra o sqlite
```

Comandos do REPL: `.tables`, `.schema t`, `.stats`, `.check` (checksum de todas as páginas), `.read arquivo.sql`.

API HTTP: `GET /health`, `GET /stats`, `GET /schema`, `POST /sql {"sql": "..."}` e `GET /` (playground).

## Decisões e trade-offs

| decisão | alternativa descartada | por que | custo aceito |
|---|---|---|---|
| página de 4096 bytes com CRC32 | sem checksum | erro de disco tem que aparecer, não virar resposta errada | 4 bytes por página e custo de CRC em toda leitura |
| WAL físico (imagem de página) + marcador de commit | WAL lógico (operação) | implementação bem menor e recuperação idempotente | WAL gordo: cada commit grava a página inteira |
| transação só em memória até o commit | undo log em disco | menos código e sem estado intermediário no arquivo | transação longa segura páginas na RAM |
| chave do índice = `valor + rid` | chave = valor | valor repetido deixa de ser caso especial e exclusão fica exata | chave cresce 8 bytes |
| codec de bytes por tipo | `pickle` ou JSON como chave | ordem de bytes tem que casar com ordem de valor | um codec por tipo, testado à parte |
| B+tree com borrow/merge | só split | árvore esparsa depois de muitos deletes cresce para sempre | mais código no caminho de remoção |
| trava de arquivo (`flock`) | nada | dois escritores no mesmo arquivo corrompem dado silenciosamente | um escritor por vez, sem fila justa |
| `LIKE` sem diferenciar caixa | case-sensitive | 90% dos usos reais esperam `nome LIKE 'ana%'` achar `Ana` | comparação um pouco mais cara |
| rid = `(página << 16) \| slot` | rowid sequencial | update/delete viram uma leitura de página e o índice guarda o endereço direto | mover linha (página cheia) muda o rid e o índice precisa ser atualizado |
| linha em binário com tag por coluna | JSON | JSON custava ~4,6 µs por linha; binário ~0,3 µs | formato não é legível com `strings` |
| catálogo em uma página JSON | tabela de sistema | simples de inspecionar e rápido | limite de ~4 KB de metadados |
| subconsulta executada por linha | materializar antes | correlated subquery sai de graça, sem cache a invalidar | O(n×m) quando o filtro externo é grande |
| `ALTER TABLE` reescreve o heap | mudar só o catálogo | formato de linha é posicional: mais simples reescrever que versionar | tabela grande paga uma cópia inteira |
| chave estrangeira por varredura | índice obrigatório no pai | funciona sem exigir índice e o volume aqui é pequeno | `DELETE` no pai custa O(n) no filho |
| leitor com trava compartilhada | MVCC | dá leitura concorrente com 30 linhas em vez de um motor de versões | leitor pode ver linhas diferentes no meio de duas consultas |
| snapshot copia as páginas para a RAM | MVCC com versões por linha | 40 linhas de código contra um motor de versões | memória O(arquivo) e escritor bloqueado durante o snapshot |
| índice de trigrama | índice de sufixo/reverso | resolve `'%algo%'` no meio, não só no fim | árvore cresce (uma entrada por trigrama distinto) |
| `VACUUM` reescreve o arquivo | free list por página | recupera espaço sem manter mapa de páginas livres | precisa de espaço em disco para o arquivo novo |
| catálogo encadeado em páginas | tabela de sistema | simples e auditável, sem bootstrap circular | leitura do catálogo percorre N páginas |
| snapshot otimista por LSN | trava de leitura | escritor continua livre durante o retrato | se o banco muda muito rápido, o snapshot tenta 8 vezes e desiste |
| free list no cabeçalho | mapa de páginas livres em arquivo separado | recupera espaço sem varrer nada | cabeçalho cresce (cabe ~1.000 páginas livres) |
| `DROP COLUMN` lógico | reescrever tabela na hora | `ALTER` deixa de copiar gigabytes por nada | coluna morta ocupa bytes até o `VACUUM` |
| `COUNT(*)` sem decodificar | ler e descartar | 2.000 linhas caem de 19 ms para 2 ms | precisa de um caminho separado no heap |
| lock global no servidor HTTP | concorrência fina | o motor não é thread-safe; fila honesta é melhor que corrida | um comando por vez |

## Decisões e limites assumidos (v0.6)

Nada aqui é TODO: é escolha com custo medido e motivo do lado.

- **Sem MVCC por versão.** O motor tem um escritor por arquivo; para leitor, o retrato por LSN entrega a
  mesma isolação (leitura consistente enquanto outro processo escreve). Versão por linha só paga quando
  existem escritores concorrentes — o que este desenho não tem. Implementar `xmin`/`xmax` aqui seria
  complexidade sem mudança observável, além de inchar cada linha e exigir coletor de versão morta.
- **Snapshot desiste depois de 8 tentativas** se o banco mudar durante a cópia — proteção contra retrato
  rasgado, não limitação de capacidade.
- **Varredura de 2.000 linhas ≈ 12 ms** (`SELECT *`, 3 colunas). É decode em Python, não o desenho:
  `COUNT(*)` sem filtro fica em ≈ 2 ms porque não decodifica linha.
- **`EXPLAIN` conta linhas** em vez de usar estatística; **índices TRIGRAM/BIGRAM** podam no máximo 4 gramas por predicado.
- **`ALTER TABLE ADD COLUMN`** não preenche linhas antigas: o `DEFAULT` é aplicado na leitura.
- **Sem `ROLLUP`, `FULL JOIN`** e `UNION` compara valores crus entre colunas de tipos diferentes.

## Histórico

| versão | entrega |
|---|---|
| 0.1 | páginas com CRC, WAL, B+tree, parser, REPL, servidor, crash test com `kill -9` |
| 0.2 | `BEGIN/COMMIT/ROLLBACK`, índices secundários, `JOIN`, `GROUP BY`/`HAVING`, `LIKE` sem caixa, merge no B+tree |
| 0.3 | subconsulta, `UNION`, `ALTER TABLE`, `DEFAULT`/`NOT NULL`, chave estrangeira, `EXPLAIN`, leitores concorrentes |
| 0.4 | catálogo multi-página, funções de janela, `ORDER BY` global na união, índice de trigrama, `BEGIN SNAPSHOT`, `VACUUM` |
| 0.5 | free list, `ALTER TABLE` incremental, snapshot sem bloquear escritor, `COUNT(*)`/scan em caminho rápido |
| 0.6 | `DROP COLUMN` físico imediato, snapshot comprimido em RAM e decode com `struct.Struct` |

## Roadmap

- v0.6 — MVCC de verdade: versão por linha com `xmin`/`xmax` (hoje o snapshot é retrato, não versão).
- v0.7 — estatísticas de coluna para o `EXPLAIN` parar de contar linha.
- v0.8 — page cache com LRU de verdade e decode vetorizado.

## Estrutura

```
tubaraodb/
  pager.py      páginas de tamanho fixo, CRC, cache, alocação
  wal.py        log físico, marcador de commit, replay idempotente
  heap.py       slotted pages + tabela (rid físico)
  rowcodec.py   linha binária (tag por coluna) e JSON de debug
  btree.py      B+tree em disco: busca, faixa, split, borrow, merge
  chaves.py     codec de chave por tipo (ordem preservada)
  catalog.py    metadados das tabelas em uma página
  parser.py     tokenizer + parser SQL → AST
  engine.py     plano, índices, transação, junção, agregação
  cli.py        REPL
  server.py     API HTTP + playground
tests/          201 testes, incluindo queda com kill -9
bench/          benchmark contra sqlite3
```

## Licença

MIT.
