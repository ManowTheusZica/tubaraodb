# 🦈 TubarãoDB

Banco de dados relacional escrito do zero em Python, sem SQLite, sem ORM e sem biblioteca de armazenamento.
Paginação própria em disco com checksum, write-ahead log com recuperação depois de queda, páginas com
diretório de slots, árvore B+ com rebalanceamento, parser SQL por descida recursiva, transações com
`BEGIN/COMMIT/ROLLBACK`, índices secundários, `JOIN`, `GROUP BY` e agregações.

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

## Status

| | |
|---|---|
| versão | 0.2.0 |
| testes | 147 passando |
| cobertura | 89% |
| linhas de código | ~2.550 (motor + parser + servidor) |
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
0,16 ms com 2000 linhas e o mesmo com 5000. O B+tree funciona, não degrada com o tamanho da tabela.
A inserção caiu de 328 para 290 linhas/s quando os índices secundários entraram — é o preço de manter
cada índice em dia a cada escrita. Reproduza com `python bench/bench.py 2000`.

## Como funciona

```
SQL
 └─ parser.py        tokenizer + descida recursiva → AST em dicionário
     └─ engine.py    plano (índice? varredura?), transação, executa
         ├─ btree.py     B+tree em disco: split, borrow, merge, chave por tipo
         ├─ chaves.py    codifica INT/REAL/TEXT/BOOL em bytes que ordenam certo
         ├─ heap.py      slotted pages, rid = (página << 16) | slot
         │    └─ rowcodec.py   linha em binário com tag por coluna
         └─ wal.py       imagens de página + marcador de commit + fsync
              └─ pager.py  páginas de 4096 bytes, CRC32 por página, cache de 512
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
CREATE TABLE [IF NOT EXISTS] t (id INT PRIMARY KEY, nome TEXT, saldo REAL)
CREATE [UNIQUE] INDEX [IF NOT EXISTS] ix ON t (coluna)
DROP INDEX [IF EXISTS] ix
DROP TABLE [IF EXISTS] t

BEGIN | COMMIT | ROLLBACK

INSERT INTO t [(col, ...)] VALUES (...), (...)
SELECT itens FROM t [alias]
  [ [INNER] JOIN t2 [alias] ON expr | LEFT JOIN t2 [alias] ON expr ]
  [WHERE expr]
  [GROUP BY item, ...]
  [HAVING expr]
  [ORDER BY col|alias [ASC|DESC], ...]
  [LIMIT n] [OFFSET n]
UPDATE t SET col = valor, ... [WHERE expr]
DELETE FROM t [WHERE expr]
```

Itens do `SELECT`: coluna (com ou sem alias de tabela), literal, `COUNT(*)`, `COUNT(DISTINCT col)`,
`SUM`, `AVG`, `MIN`, `MAX`, tudo com `AS apelido` opcional. `*` expande as colunas das tabelas do `FROM`
e dos `JOIN`.

Em `WHERE`: `= <> != < > <= >=`, `AND`, `OR`, `NOT`, parênteses, `LIKE` (`%` e `_`), `IN (...)`,
`IS [NOT] NULL` e comparação entre colunas. Erro de sintaxe carrega a posição e o trecho.

## Rodando

```bash
pip install -e ".[dev]"

python -m tubaraodb banco.db          # REPL: SQL terminado em ;
python -m tubaraodb.server banco.db   # API + playground em http://127.0.0.1:8000
pytest --cov=tubaraodb                # 147 testes
python bench/bench.py 2000            # benchmark contra o sqlite3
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
| lock global no servidor HTTP | concorrência fina | o motor não é thread-safe; fila honesta é melhor que corrida | um comando por vez |

## Limites conhecidos (v0.2, sem maquiagem)

- **Sem subquery** (`SELECT ... WHERE id IN (SELECT ...)`) e sem `UNION`.
- **Sem `ALTER TABLE`**, chave estrangeira, `CHECK` ou `DEFAULT`.
- **Sem `EXPLAIN`**: o plano funciona, mas não é auditável por comando.
- **Um escritor por arquivo.** O segundo processo recebe erro claro; não existe fila nem leitura concorrente.
- **`GROUP BY` sem `ROLLUP`** e sem funções de janela.
- **`LIKE` sem índice quando o padrão não é prefixo** (`%algo` varre a tabela).
- **Catálogo limitado a ~4 KB** de metadados (nome de tabela/coluna, não dados).
- **Sem página livre reaproveitada:** `DROP TABLE` não devolve páginas ao arquivo.
- **Varredura sequencial é lenta de propósito:** 2000 linhas ≈ 8 ms por causa de Python, não do desenho.

## Roadmap

- v0.3 — `EXPLAIN` com o plano escolhido e custo estimado; subquery em `WHERE`.
- v0.4 — `ALTER TABLE ADD COLUMN` e reaproveitamento de página livre.
- v0.5 — MVCC com snapshot isolation para leitura concorrente de verdade.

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
tests/          147 testes, incluindo queda com kill -9
bench/          benchmark contra sqlite3
```

## Licença

MIT.
