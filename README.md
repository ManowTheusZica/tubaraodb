# 🦈 TubarãoDB

Banco de dados relacional escrito do zero em Python, sem SQLite, sem ORM e sem biblioteca de armazenamento.
Paginação própria em disco com checksum, write-ahead log com recuperação depois de queda, páginas com
diretório de slots, árvore B+ persistente para a chave primária, parser SQL por descida recursiva e
executor com plano que escolhe entre índice e varredura.

Não é um wrapper. `sqlite3` só aparece no benchmark, como régua.

![console do TubarãoDB](docs/console.png)

![como funciona](docs/arquitetura.png)

```
CREATE TABLE contas (id INT PRIMARY KEY, nome TEXT, saldo REAL, ativo BOOL);
INSERT INTO contas VALUES (1, 'Ana', 1250.50, true);
SELECT nome FROM contas WHERE id = 1;
```

## Status

| | |
|---|---|
| versão | 0.1.0 |
| testes | 123 passando |
| cobertura | 92% |
| linhas de código | ~1.900 (motor + parser + servidor) |
| Python | 3.9+ (testado em 3.11, 3.12, 3.13 e 3.14) |
| dependências | nenhuma (só stdlib); pytest/coverage apenas para desenvolvimento |

## Números medidos

2000 linhas inseridas no mesmo notebook, um commit por linha (`fsync` ligado nos dois lados):

| operação | TubarãoDB | SQLite (WAL, synchronous=FULL) |
|---|---|---|
| inserção (1 commit/linha) | 328 linhas/s | 1.141 linhas/s |
| busca por chave (p50) | **0,10 ms** | 0,01 ms |
| busca por chave (p95) | 0,13 ms | 0,02 ms |
| faixa de 50 linhas | 0,75 ms | 0,10 ms |
| update de 100 linhas | 119 ms | 1,2 ms |
| delete de 100 linhas | 17 ms | 0,4 ms |
| arquivo | 148 KB | 52 KB |

Leitura honesta: em throughput bruto o SQLite ganha em tudo, e era esperado — 12 anos de otimização em C
contra algumas semanas de Python. O que o número mostra é que a **busca por chave é O(altura da árvore)**
(0,10 ms com 2000 linhas e o mesmo com 5000), ou seja, o B+tree funciona: não degrada com o tamanho da tabela.
Reproduza com `python bench/bench.py 2000`.

## Como funciona

```
SQL
 └─ parser.py        tokenizer + descida recursiva → AST em dicionário
     └─ engine.py    plano (índice? varredura?), executa, autocommit
         ├─ btree.py     B+tree em disco (chave primária)
         ├─ heap.py      slotted pages, rid = (página << 16) | slot
         │    └─ rowcodec.py   linha em binário com tag por coluna
         └─ wal.py       imagens de página + marcador de commit + fsync
              └─ pager.py  páginas de 4096 bytes, CRC32 por página, cache de 512
```

Caminho de um `INSERT`:

1. o executor conforma os tipos e checa chave primária no B+tree;
2. a linha vira binário e é gravada na última página com espaço (ou numa nova);
3. o rid físico é inserido no B+tree;
4. no commit, todas as páginas sujas viram registros no WAL **e só então** um marcador de COMMIT;
5. `fsync` no WAL, páginas copiadas para o arquivo do banco, `fsync`, WAL truncado.

Se a máquina morrer entre 4 e 5, o próximo `open` reaplica o lote. Se morrer no meio de 4, o marcador não
existe e o lote inteiro é descartado — nunca fica meio comando.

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
CREATE TABLE [IF NOT EXISTS] t (id INT PRIMARY KEY, nome TEXT, saldo REAL, ativo BOOL)
DROP TABLE [IF EXISTS] t
INSERT INTO t [(col, ...)] VALUES (...), (...)
SELECT col, ... | * FROM t
  [WHERE expr] [ORDER BY col [ASC|DESC], ...] [LIMIT n] [OFFSET n]
UPDATE t SET col = valor, ... [WHERE expr]
DELETE FROM t [WHERE expr]
```

Em `WHERE`: `= <> != < > <= >=`, `AND`, `OR`, `NOT`, parênteses, `LIKE` (`%` e `_`), `IN (...)`,
`IS [NOT] NULL`, e comparação entre colunas. Erro de sintaxe carrega a posição e o trecho.

Fora do escopo (por enquanto): `JOIN`, `GROUP BY`, subquery, `ALTER TABLE`, chave estrangeira, `NULL` em
chave primária (bloqueado de propósito).

## Rodando

```bash
pip install -e ".[dev]"

python -m tubaraodb banco.db          # REPL: SQL terminado em ;
python -m tubaraodb.server banco.db   # API + playground em http://127.0.0.1:8000
pytest --cov=tubaraodb                # 123 testes
python bench/bench.py 2000            # benchmark contra o sqlite3
```

Comandos do REPL: `.tables`, `.schema t`, `.stats`, `.check` (checksum de todas as páginas), `.read arquivo.sql`.

API HTTP: `GET /health`, `GET /stats`, `GET /schema`, `POST /sql {"sql": "..."}` e `GET /` (playground).

## Decisões e trade-offs

| decisão | alternativa descartada | por que | custo aceito |
|---|---|---|---|
| página de 4096 bytes com CRC32 | sem checksum | erro de disco tem que aparecer, não virar resposta errada | 4 bytes por página e custo de CRC em toda leitura |
| WAL físico (imagem de página) + marcador de commit | WAL lógico (operação) | implementação bem menor e recuperação idempotente | WAL gordo: cada commit grava a página inteira |
| autocommit por comando | transação multi-comando | v0.1 precisava de atomicidade simples e correta | não existe `BEGIN/COMMIT` manual nem rollback parcial |
| rid = `(página << 16) \| slot` | rowid sequencial | update/delete viram uma leitura de página, e o índice pode guardar o endereço direto | mover linha (página cheia) muda o rid e o índice precisa ser atualizado |
| linha em binário com tag por coluna | JSON | JSON custava ~4,6 µs por linha; binário ~0,3 µs — a varredura de 2000 linhas caiu de 22 ms para 8 ms | formato não é legível com `strings` |
| B+tree com chaves únicas, sem merge/borrow na remoção | remoção com rebalanceamento | split é obrigatório para não corromper; merge é só desperdício de espaço | páginas podem ficar esparsas depois de muitos deletes |
| catálogo em uma página JSON | tabela de sistema | simples de inspecionar e rápido | limite de ~4 KB de metadados |
| cache de páginas de 512 entradas | leitura direta sempre | insere/lê sem ir ao disco toda hora | memória fixa e risco de dado velho se o cache não for invalidado na escrita (é) |
| lock global no servidor HTTP | concorrência fina | o motor não é thread-safe; fila honesta é melhor que corrida | um comando por vez |

## Limites conhecidos (v0.1, sem maquiagem)

- **Sem transação multi-comando.** Cada instrução é uma transação. `BEGIN` não existe.
- **Um índice só:** a chave primária, e apenas em coluna `INT`. `TEXT` como PK não usa índice.
- **Sem rebalanceamento no delete.** A árvore não corrompe, mas pode ficar com folhas vazias.
- **`LIKE` é case-sensitive** e não usa índice.
- **Sem concorrência entre processos.** Um processo por arquivo; dois escritores simultâneos corrompem.
- **Varredura sequencial é lenta de propósito:** 2000 linhas ≈ 8 ms por causa de Python, não do desenho.
- **Sem `JOIN`, `GROUP BY`, agregação, subquery, `ALTER`.**
- **Catálogo limitado a ~4 KB** de metadados.
- **Sem página livre reaproveitada:** `DROP TABLE` não devolve páginas ao arquivo.

## Roadmap

- v0.2 — merge/borrow no B+tree, `BEGIN/COMMIT/ROLLBACK` com undo log, página livre reaproveitada.
- v0.3 — índice secundário em coluna `TEXT`/`REAL`, `GROUP BY` + agregações (`COUNT`, `SUM`, `AVG`).
- v0.4 — `JOIN` por nested loop com índice, `EXPLAIN` mostrando o plano escolhido.
- v0.5 — MVCC com snapshot isolation e controle de concorrência entre processos.

## Estrutura

```
tubaraodb/
  pager.py      páginas de tamanho fixo, CRC, cache, alocação
  wal.py        log físico, marcador de commit, replay idempotente
  heap.py       slotted pages + tabela (rid físico)
  rowcodec.py   linha binária (tag por coluna) e JSON de debug
  btree.py      B+tree em disco: busca, faixa, split, remoção
  catalog.py    metadados das tabelas em uma página
  parser.py     tokenizer + parser SQL → AST
  engine.py     plano, execução, tipos, autocommit
  cli.py        REPL
  server.py     API HTTP + playground
tests/          123 testes, incluindo queda com kill -9
bench/          benchmark contra sqlite3
```

## Licença

MIT.
