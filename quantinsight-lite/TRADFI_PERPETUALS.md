# Perpétuos TradFi em USDT

O módulo `quantinsight.market_data.tradfi_perpetuals` fornece a projeção explícita
`assetClass=tradfi_perpetuals`, esquema 1. O catálogo cripto continua sendo o padrão.
A [seleção exclusiva de ações](STOCK_PERPETUALS.md) preserva a exigência de evidência
individual para a BingX. Ambos recebem linhas públicas, revisões e eventos datados,
sem credenciais, ordens ou decisões de conta.

## Origem e classificação

- Na Bybit, use todas as páginas lineares V5 de instrumentos. A captura de 18/12/2026
  às 02h16 UTC contém 339 contratos TradFi entre 950 linhas. Há 254 ações,
  72 ETFs, oito commodities, quatro pares de câmbio e um nome ambíguo.
- Na BingX, junte os registros de `/openApi/swap/v2/quote/contracts` aos de
  `/openApi/swap/v1/quote/tradingSchedule` pelo símbolo nativo e, quando fornecido,
  pelo ID da listagem. A classe oficial da agenda e a família nativa devem concordar.
  O campo `nonCryptoStock` também abrange ETFs. Sem revisão datada esses 686 contratos
  permanecem em `stock_unclassified`. A amostra inclui ainda 27 commodities,
  44 pares de câmbio e dez índices. O estado 25 requer confirmação de sessão fechada.
  As permissões de API são registradas separadamente.
- `listedCount` conta as linhas brutas. `stockCount` conta a classificação bruta
  de ações da fonte. `tradfiCount` conta candidatos TradFi identificados e
  `classCounts` agrupa os admitidos por `marketClass`. Os valores possíveis são
  `stock`, `etf`, `stock_unclassified`, `commodity`, `index` e `forex`.
- O início da série de pesquisa nativa é limitado por lançamento, início de validade
  da revisão e transição regular publicada. Forneça em `events` as transições
  históricas, ajustes, suspensões e renomeações de cada mercado. Uma fotografia
  atual do instrumento não prova o estado de uma pré-listagem no passado.
  Use `catalog_at` com observações históricas para decidir no tempo da informação.
- Sem evidência de conversão, os fatores 1 representam preço e quantidade da API
  no próprio mercado. `nativeSize` preserva o campo `size` da BingX. Um ID iniciado
  por `native:` só é válido na listagem de origem, inclusive se os dois registros
  usarem o mesmo texto. O cruzamento requer duas revisões compatíveis de
  classe, emissor, mercado, validade, unidades e fator de preço.

## Reprodução offline

Execute na raiz de cada edição, com as dependências instaladas.

```bash
export PYTHONPATH="$PWD/src"
python -B -m unittest discover -s tests -p 'test_*perpetuals.py'
python -B - <<'PY'
import gzip, json, pathlib, quantinsight
from quantinsight.market_data import tradfi_perpetuals as api
from quantinsight.structure_flow.common import canonical_hash
from quantinsight.structure_flow.feeds import candle_from_ohlcv

print(quantinsight.__file__)
path = pathlib.Path("tests/fixtures/structure_flow/bingx_tradfi_20261218.json.gz")
sample = json.loads(gzip.decompress(path.read_bytes()))
at, end = sample["atMs"], sample["requestFloorMs"]
catalog = api.build_catalog("bingx", sample["contracts"], [], at, schedules=sample["schedules"])
print(catalog["classCounts"], canonical_hash(api.select_universe(catalog, None, at)))
snapshot = api.PerpetualSnapshot.from_dict(catalog)
with snapshot.activate(at, max_age_ms=7200000):
    for symbol, capture in sample["series"].items():
        rows = api.normalize_bingx_kline_rows(
            symbol, capture["klines"], requested_at_ms=end, received_at_ms=at)
        bars = [candle_from_ohlcv(r, available_at_ms=at) for r in rows if r.closed]
        opens = [b.start_ms for b in bars]
        report = api.coverage(catalog["listings"][symbol], opens, opens[0], end,
                              900000, warmup=41, as_of_ms=at)
        print(symbol, bars[0].book.book, report["status"], report["validBars"],
              len(report["unknownOpenMs"]), report["usableBars"])
PY
```

A captura reconciliada tem corte às 03h25 UTC. A seleção completa sem revisões
tem SHA-256 `bb5934d59c2b31c3aafddb36bf83be786a96e1b28b9938bba80c2f7225b8d949`.
Os limites do pedido e recebimento no exemplo servem para a reprodução.
A captura não mede a latência do Monitor.

| Bybit | BingX | ID BingX | LAST e MARK por série | Funding realizado |
|---|---|---|---|---|
| AMDSTOCKUSDT | NCSKAMD2USD-USDT | 102497 | 499 fechados e 1 aberto | 19 |
| XAUUSDT | NCCOGOLD2USD-USDT | 101773 | 499 fechados e 1 aberto | 37 |
| CLUSDT | NCCO1OILWTI2USD-USDT | 102399 | 499 fechados e 1 aberto | 37 |

As colunas de mercado ajudam a identificar os nomes pesquisados. Cada listagem
requer sua própria revisão antes de mapear destinos. A agenda cobre 45 barras fechadas
de 15 minutos por instrumento. Outras 454 têm sessão desconhecida. Com aquecimento de
41 barras restam quatro por instrumento. Cada captura de profundidade é pontual e
não comprova o preço de execução histórico.

## Agendas históricas

Para incluir sessões já observadas na mesma listagem, envie o campo opcional
`archivedSessions` na linha de `tradingSchedule`. Cada registro contém
`startTime`, `endTime`, `type` e `publishedAtMs` em milissegundos UTC.
O consumidor deve verificar a identidade de origem e registrar a disponibilidade
efetiva de cada publicação. Os intervalos são semiabertos e precisam terminar
antes ou no início da primeira janela atual, sem sobreposição entre si, já encerrados
e publicados no corte. O horário de publicação individual limita o que era conhecido
em cada barra. Lacunas continuam desconhecidas. A atualização do arquivo de sessões
altera a revisão do catálogo e preserva a chave de uma listagem inalterada.

## Livros, publicação e revisão

`PerpetualSnapshot.from_dict` aceita os dois universos e mantém os livros legados
de ações da Bybit. Nos livros novos a chave inclui corretora, revisão e símbolo
nativo. Use `contract.check_native(row, observed_at_ms=at)` para conferir identidade
e filtros de uma linha recente. Na BingX passe também `schedule=agenda`.
Entre 02h16 e 03h25 o mínimo de quantidade mudou em 252 das 767 listagens TradFi
da BingX. Esse filtro participa da revisão. Preserve a revisão congelada do sinal
e confira os limites atuais separadamente na admissão.

A normalização pública separa LAST de MARK. A via de candles para o detector aceita
REST BingX com namespace `bingx:usdt_swap`, valida símbolo, endpoint e fechamento
e conserva a hora de recebimento. Um registro observado exige pedido realizado
depois do fechamento. O modo reconciliado identifica dados baixados posteriormente.
Reconstrução histórica com latência sintética deve declarar `simulated`.
O teste incremental compara o detector, o diário SQLite temporário e a restauração
de pivôs, com preços simulados e identidade nativa. Essa evidência verifica
determinismo e isolamento. Não há avaliação de retorno nem autorização operacional.

Confira a origem do módulo, os hashes da seleção e dos dados, as sessões desconhecidas,
as mudanças de filtro e a identidade dos eventos após cada integração. Para reverter,
retorne o consumidor e o motor às revisões compatíveis anteriores, preservando
arquivos de catálogo, históricos, recibos, posições e proteções.
