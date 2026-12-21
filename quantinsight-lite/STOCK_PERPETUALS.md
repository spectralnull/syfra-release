# Perpétuos de ações

O contrato JSON `stock_perpetuals`, esquema 1, trata dados públicos em milissegundos UTC.
A seleção é explícita. `capture_bybit_universe()` continua a percorrer todas as páginas
V5 de `category=linear` e a expor cripto por padrão. A visão de ações usa os mesmos
dados por meio de `snapshot.stock_catalog(reviews, events=events)`. A BingX usa
`capture_bingx_catalog(provider, reviews, events=events)` e os dados de contratos e
horários publicados pela [Open API](https://bingx-api.github.io/docs/). Ambos os métodos
de captura exigem uma chamada deliberada do consumidor. O exemplo abaixo é offline.

## Reprodução nas duas edições

Na raiz de cada edição, execute com Python 3.11+ e as dependências do projeto.

```bash
export PYTHONPATH="$PWD/src"
python -B -m unittest discover -s tests -p test_stock_perpetuals.py
python -B - <<'PY'
import hashlib, json, pathlib, quantinsight
from quantinsight.market_data.stock_perpetuals import build_catalog, select_universe
from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
print(quantinsight.__file__)
data = json.loads(pathlib.Path("tests/fixtures/stock_perpetuals.json").read_bytes())
at = data["atMs"]
src, dst = (build_catalog(name, data[name], data["reviews"], at,
                          schedules=data["schedules"], events=data["events"])
            for name in ("bybit", "bingx"))
view = select_universe(src, dst, at)
print({s: (r["symbol"], r["listingId"]) for s, r in view["mappings"].items()})
print(view["unmapped"], view["excluded"])
print(hashlib.sha256(json.dumps(view, sort_keys=True, ensure_ascii=False,
                                separators=(",", ":")).encode()).hexdigest())
snap = BybitUniverseSnapshot.from_dict(src)
with snap.activate(at, max_age_ms=7200000):
    print(snap.contract_at("ANTUSDT", decision_at_ms=at, max_age_ms=7200000))
PY
```

Para a amostra, as duas edições produzem o SHA-256
`bf854f45033b5f87417291862669809b6002223e8d34e0add68ed647265637cb`.
A captura pública de 18/12/2026 às 02h16 UTC, corte local 02h17, fica em
`tests/fixtures/structure_flow/*_20261218.json.gz`. A Bybit devolveu 950 contratos,
257 com `symbolType=stock`, dos quais 254 passaram pelo filtro de cadastro. Os nomes de
AMZU e YINN incluem ETF. O de AVGO menciona derivativos e requer esclarecimento.
A BingX devolveu 1.365 contratos, 686 marcados `nonCryptoStock`, inclusive ETFs e
380 contratos então fechados. O código aceita o par observado de estado 25 com
`marketStatus=close` para cadastro, mantendo novas aberturas indisponíveis. Deve-se
revalidar o estado antes de negociar.

| Bybit | BingX | Evidência |
|---|---|---|
| ANTUSDT 2755 | NCSKANTHROPIC2USD-USDT 102766 | O nome de exibição BingX é ANTUS(ANTHROPIC)-USDT |
| NVDAUSDT 2626 | NCSKNVDA2USD-USDT 101963 | O nome de exibição BingX é NVDA-USDT |
| ANTAUSDT 3005 | Sem correspondente no recorte | Emissor Antalpha |
| Sem correspondente no recorte | NCSKAAPL2USD-USDT 101959 | Fonte BingX independente |

Os identificadores acima reproduzem a captura. A validade das unidades, da classe e do vínculo
entre bolsas é **simulada** nas revisões da amostra. Três revisões positivas de teste permitem
exercitar a seleção BingX. Nenhum ID da amostra é configurado no motor. O exemplo não fornece
homologação, autorização, elegibilidade para uma conta, profundidade histórica ou evidência de lucro.

## Cadastro, sessões e eventos

- Envie a `build_catalog` linhas brutas do mesmo ambiente, revisões e relógios confiáveis.
  A [Bybit documenta a paginação](https://bybit-exchange.github.io/docs/v5/market/instrument)
  e [distingue os tipos stock, ETF e xstocks](https://bybit-exchange.github.io/docs/v5/enum).
  A seleção usa tipo, produto, estado, prazo, liquidação, região, ticker e nome, rejeitando
  classes conflitantes. Sem revisão, a identidade fica limitada à listagem Bybit,
  em unidades nativas, e o início regular comprovado é a própria observação.
  A identificação automática não substitui uma auditoria independente do emissor.
- Cada revisão vincula `exchange`, `environment`, `symbol`, `listingId`, `kind=individual_stock`,
  `underlyingId`, `issuer`, `shareClass`, `referenceMarket`, `underlyingTicker`,
  `unitsPerContract`, `priceFactor`, `source`, `reviewedAtMs`, `validFromMs`, `validUntilMs`.
  Na BingX, vincule ainda `displayName` e `nativeSize`. O campo `size` da API fica separado
  do fator de conversão. A BingX sempre requer revisão do subjacente. Uma relação ambígua ou
  com unidades divergentes exclui o mapeamento. `intersection=True` retém apenas os mapeados.
  Uma lista vazia seleciona zero instrumentos. Omitir `symbols` seleciona o catálogo inteiro.
- `catalog_at` e `bybit_universe_at(..., asset_class="stock_perpetuals")` selecionam apenas
  revisões conhecidas no corte. Identidade de cache inclui instrumento e revisão. Use
  `listing["symbol"]` nas APIs. `book` é uma chave interna para os detectores.
- `calendar` aceita modo `continuous` ou `sessions`, publicação e janelas
  `[startMs,endMs)` publicadas em UTC, incluindo pausas, leilões e suspensões.
  Forneça as janelas efetivas já convertidas para UTC para feriados e mudanças de horário.
  A [Bybit descreve a negociação contínua com interrupções](https://www.bybit.com/en/learn/bybit-tradfi/trade-tradfi-perpetuals-bybit).
  A janela de sete dias recebida da BingX não é extrapolada para o passado.
  `session_at` separa horário de autorização e disponibilidade de preços.
- Eventos identificados por corretora, ambiente, listagem, `id`, `kind`, `source`,
  `publishedAtMs` e `effectiveAtMs` separam desdobramentos, grupamentos, dividendos, alterações
  de unidade, renomeações e início do período regular. O [aviso de ajuste Bybit](https://announcements.bybit.com/en/article/important-anthropicusdt-split-and-rename-nov-16--artfe526916e960/)
  indicava fator 13,116 em 16/11. O [início regular](https://announcements.bybit.com/en/article/bybit-to-convert-antusdt-pre-market-perpetual-contract-to-standard-perpetual-contract--art2b5b655d2b6d/)
  foi marcado para 19/11 às 17h30 UTC. A [BingX anunciou ajuste independente](https://bingx.com/en/support/articles/18397397995791)
  em 17/11 das 08h30 às 11h10 UTC. O motor preserva preços originais e reinicia o aquecimento
  salvo continuidade explícita em séries já ajustadas ou sem alteração de escala. Isso evita
  duplicar [ajustes da corretora](https://www.bybit.com/en/help-center/article/Stock-Splits-and-Reverse-Stock-Splits-for-TradFi-Perpetual-Contracts).
- `coverage` confere intervalos LAST fechados de um instrumento já validado. Aceita aberturas
  UTC ou registros com `openMs`, disponibilidade e identidade nativa. Informa lacunas e
  segmentos sem inserir candles. `timed_exit` usa a contagem da origem e a primeira cotação
  admissível do destino. A execução e as proteções ficam no consumidor.
- `BingXNormalizedProvider` oferece `get_ohlcv`, `get_mark_ohlcv` e `get_funding_rate`
  com janelas explícitas. O volume MARK não prova liquidez. Históricos podem ter lacunas ou
  retenção limitada. O [contrato de livros nativos](TRADFI_PERPETUALS.md)
  integra candles da BingX aos mesmos detectores de Sweep, com identidade própria.
  Um ID com prefixo `native:` fica restrito à própria listagem.

Ao integrar, compare SHA-256 dos dados, da seleção e das fontes, validade de listagem,
período regular, segmentos, relógios de publicação e proveniência dos sinais. Para reverter,
retorne à revisão anterior mantendo catálogos, recibos, históricos, posições e proteções.
