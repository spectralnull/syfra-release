# QuantInsight Lite

Biblioteca Python autônoma para Syfra e AlgoMaker. A referência é o QuantInsight
`6ea3463ffc47b34e4658708c67bb7640a95f5e39`. O pacote mantém o nome
`quantinsight`, a versão `0.1.0` e os caminhos de importação que o worker usa.
O verificador Windows consulta esses metadados e o SHA-256 de
`structure_flow/bybit_factory.py`. A edição é identificada por
`quantinsight.__edition__ == "lite"`, pela revisão Git e pelo manifesto da entrega.

## Usar no Syfra

Com este checkout, `syfra` e `zustmme` lado a lado, execute a partir de
`quantinsight-lite` em uma sessão de desenvolvimento. O exemplo roda localmente
e não inicia os serviços.

```bash
export QUANTINSIGHT_ROOT="$PWD"
export SYFRA_STRATEGY_RUNTIME_DIR="$(cd ../zustmme && pwd)"
export ALGOMAKER_PYTHON="$(cd ../syfra && python3 -B -c 'from research.databank import motor_python; print(motor_python())')"
export QI_EXTRA_PACKAGES="$(cd ../syfra && python3 -B -c 'from validation.sources import EXTRA; print(EXTRA)')"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src:$QI_EXTRA_PACKAGES"
"$ALGOMAKER_PYTHON" -B -c 'import quantinsight as q; print(q.__edition__, q.__file__)'
"$SYFRA_STRATEGY_RUNTIME_DIR/ops/start-worker.sh" occ-example
```

O launcher e o worker recebem `QUANTINSIGHT_ROOT` pelo ambiente. Para processos
Python diretos, mantenha `src` no início do `PYTHONPATH`. Aponte
`QI_EXTRA_PACKAGES` para as dependências do Python 3.11 usado pelo motor.
O worker exige Plotly no preflight e na proveniência de OCC. A biblioteca
usa NumPy, pandas, requests e websockets. Os adaptadores nativos dependem do
AlgoMaker fornecido pelo operador. Este projeto não distribui o motor.

O wheel pode ser construído com `python -m pip wheel --no-deps .` em ambiente
de build isolado. Para a integração completa use a árvore de fontes, pois o
worker também consulta `pyproject.toml` e carrega dois arquivos de `scripts/`
por caminho. Use ambientes distintos para as duas edições. Elas ocupam o
mesmo namespace e têm a mesma identidade para o pip.

## Contratos mantidos

| Consumidor | Recursos |
| --- | --- |
| Factory e Monitor | Universo Bybit Linear, candles LAST, relógios, publicação, journal, pivôs, sweeps, MSS, regras de cobertura e seleção OOS |
| AlgoMaker | Colunas de estrutura e derivativos, registro local de QI_MSS e QI_OCC_EMA, filtros e sinais compostos |
| Estratégias do worker | `sma_crossover_long_rsima@1.0.0`, `open_close_cross_ema_15m@1.0.0`, replay incremental, reversões, brackets, taxas e proteções |
| Coleta e replay | Negócios públicos Bybit, CVD, OI, funding, heatmap estimado, capturas e revisão temporal |
| Syfra | Preço MARK e profundidade pública BingX, contratos normalizados e detecção de estrutura |

O catálogo reduzido exclui as demais estratégias, os clientes de outras
integrações, hedge, painéis, inteligência macro e on-chain e visualizações.
Alguns tipos compartilhados e nomes de endpoints permanecem para validar a
identidade dos dados. Não há coleta implícita, gerenciamento de contas ou envio
de ordens. O pacote completo continua sendo a referência para outros projetos.

## Verificar e atualizar

```bash
"$ALGOMAKER_PYTHON" -B -m unittest discover -s tests
"$ALGOMAKER_PYTHON" -B tests/compare.py ../../quantum/quantinsight ../zustmme
(cd ../syfra && npm run validate -- plan --base HEAD)
(cd ../syfra && npm run validate:matrix)
```

As unidades usam mercados simulados e capturas públicas versionadas.
A comparação opcional usa dois processos com diretórios temporários e rede
bloqueada. Ela confronta versões, assinaturas de regra, sinais OCC, combinação
OCC com sweep, 300 decisões SMA após 1.000 barras de aquecimento, ledger SMA,
800 barras MSS com semente 111, prazos de sweep e fronteiras OOS. Compara os
campos serializados exatamente, excluindo apenas a hora de geração do relatório.
As indisponibilidades de aquecimento de MSS são representadas por `null`.
A primeira divergência interrompe o teste. Os resumos SHA-256 permitem repetir
a comparação sem guardar dados de operação.

Ao atualizar, confira os imports e carregamentos dinâmicos de Syfra e zustmme.
Preserve os módulos de cálculo e as versões de estratégia. Em módulos mistos,
revise as dependências dos métodos retidos, em particular os provedores REST.
Execute novamente as unidades e a comparação. No Syfra, confronte a origem
selecionada com o relatório da edição anterior usando
`python3 -B -m validation run --reference-report ID --fresh`.
A matriz inclui o contrato `quantinsight-runtime`.

Após uma troca autorizada, confira a origem carregada, os hashes dos modelos,
os IDs de sinais, o fechamento e a disponibilidade dos candles e a cobertura
dos recibos. O caminho e a identidade das fontes podem mudar o `modelsHash`.
Uma divergência exige reconciliação antes de reutilizar campanhas. Para
reverter, restaure o ambiente e o artefato anteriores junto com a origem
original. Preserve os históricos, ledgers, ordens e proteções. Estes testes
não demonstram rentabilidade nem autorizam operação.

## Licenças e redistribuição

O código original e o código reutilizado com autorização nesta edição estão sob a [licença MIT](LICENSE). Copyright (c) 2026 SPECTRALNULL.

O arquivo [engine.py de Market Structure Shift](src/quantinsight/indicators/market_structure_shift/engine.py) conserva a [MPL-2.0](LICENSES/MPL-2.0.txt). Veja os [avisos de origem e redistribuição](NOTICE.md). O build do wheel requer setuptools 77.0.3 ou superior para os metadados de licença.
