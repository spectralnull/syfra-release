# Liquidity Sweep V6-A · Bybit 15m · T8 e T16 · BingX

[Documentação](../README.md#exemplos) · Exemplos

> Este exemplo menciona uma conta Live. Confira o destino na [prévia da pesquisa](../operacao/operar-pesquisa.md#escolher-onde-executar). O texto não autoriza ordens.

Copie o bloco abaixo para o `/pesquisa`.

```text
Utilize o motor do AlgoMaker com o Liquidity Sweep V6-A
da QuantInsight como único sinal de entrada.

UNIVERSO DE PESQUISA

Analise candles LAST fechados de 15 minutos de todos os
perpétuos cripto da Bybit Linear liquidados em USDT.

REGRAS DE ENTRADA

Preserve os parâmetros originais do detector Liquidity
Sweep V6-A, incluindo o filtro de contradição direcional.

Para compra, exija que a mínima do candle atravesse a
borda inferior da zona de liquidez e que o fechamento
ocorra acima da borda superior dessa mesma zona.

Para venda, exija que a máxima do candle atravesse a
borda superior da zona de liquidez e que o fechamento
ocorra abaixo da borda inferior dessa mesma zona.

Utilize exclusivamente zonas de liquidez válidas e
conhecidas antes do evento de sweep.

Não utilize indicadores técnicos adicionais.

REGRAS DE SAÍDA

Teste exclusivamente as saídas temporais T8 e T16
(sweepExits=timed). Avalie cada variante de forma
independente, com as mesmas regras de entrada.

T8 — Encerre 100% da posição a mercado após 8 candles
de 15 minutos (2 horas).

T16 — Encerre 100% da posição a mercado após 16 candles
de 15 minutos (4 horas).

Aplique as saídas antes de apurar as métricas líquidas e
executar as provas WhatIf.

DIMENSIONAMENTO DO BACKTEST

Utilize capital inicial de 200 USDT por backtest
independente.

Utilize dimensionamento dinâmico pelo patrimônio
disponível (backtestSizing=available_equity).

Use 1x no backtest de T8 e T16, em compras e vendas.
backtestLeverage=unleveraged

Em cada entrada, utilize 100% do patrimônio disponível
naquele instante, sem alavancagem no backtest, reservando
os custos necessários para abertura e respeitando a
precisão, o lote mínimo e o valor mínimo do contrato.

Recalcule o tamanho da posição após cada operação,
incorporando lucros, prejuízos, taxas e funding,
com reinvestimento integral dos resultados.

Não utilize nominal fixo por entrada.

Esse dimensionamento aplica-se exclusivamente ao
backtest do Factory e deve permanecer independente
da gestão de capital do Monitor live.

MINERAÇÃO E CRITÉRIOS DE APROVAÇÃO

Reserve os últimos 180 dias UTC completos para o teste
fora da amostra, utilizando o período adicional necessário
para aquecimento dos indicadores.

Avalie independentemente cada contrato e cada modalidade
de saída T8 e T16.

Contabilize integralmente taxas de negociação, slippage
e funding histórico da Bybit.

Exija no mínimo 20 operações encerradas por estratégia
durante o período fora da amostra (minClosedTrades=20).

Exija simultaneamente os quatro critérios abaixo.

- Profit Factor líquido > 1,20.
- Drawdown máximo < 10%.
- Mínimo de 20 operações encerradas.
- Aprovação na prova WhatIf eliminatória.

Realize todas as comparações utilizando os valores
originais das métricas, antes de qualquer arredondamento.

PROVAS DE RESISTÊNCIA WHATIF

Execute três provas WhatIf independentes sobre o livro
original de operações encerradas de cada estratégia
no período final fora da amostra.

Utilize o executor Factory.closed_net, preservando
os resultados líquidos individuais, taxas, slippage,
funding e dimensionamento histórico.

PROVA WHATIF 1 — ELIMINATÓRIA

Remova exatamente a operação mais lucrativa.

Exija Profit Factor líquido estritamente superior
a 1,15 após a remoção.

Utilize removeCount=1, mode=eliminatory,
minProfitFactor=1.15 e comparison=gt.

PROVA WHATIF 2 — INFORMATIVA

Remova exatamente as duas operações mais lucrativas.

Recalcule e registre o Profit Factor líquido
das operações restantes.

Utilize removeCount=2 e mode=informative.

Não utilize o resultado desta prova como critério
eliminatório.

PROVA WHATIF 3 — INFORMATIVA

Remova exatamente as três operações mais lucrativas.

Recalcule e registre o Profit Factor líquido
das operações restantes.

Utilize removeCount=3 e mode=informative.

Não utilize o resultado desta prova como critério
eliminatório.

CONDIÇÕES GERAIS DO WHATIF

Cada prova deve partir do livro original completo.

As remoções não devem ser cumulativas entre as provas.

Preserve todas as demais operações, seus resultados
líquidos, quantidades executadas e custos históricos.

Não refaça o dimensionamento das operações posteriores
em decorrência das exclusões.

Preserve o patrimônio final, o drawdown e as métricas
originais do backtest como referência.

O requisito mínimo de 20 operações encerradas deve
ser aplicado antes das remoções do WhatIf.

Registre os resultados das três provas individualmente
por contrato e estratégia, disponibilizando-os nos
recibos e na janela Evidências.

ENCAMINHAMENTO AO MONITOR

Encaminhe ao Monitor exclusivamente as estratégias
da V6-A aprovadas em todos os critérios obrigatórios,
incluindo a prova WhatIf eliminatória.

Preserve os parâmetros e as modalidades de saída
das estratégias aprovadas.

Não flexibilize automaticamente os critérios de
aprovação para atingir uma quantidade mínima
de estratégias.

Não encaminhe estratégias com contabilidade incompleta
ou provas eliminatórias indisponíveis.

GESTÃO DE CAPITAL DO MONITOR LIVE

Utilize a conta BingX Mainnet selecionada na topbar
como destino da execução live. Preserve o modo One-way
da conta e não altere a configuração da exchange.

Execute somente sinais de contratos com equivalente
USDT-M ativo e elegível na BingX.

Dedique 200 USDT de margem total ao Monitor Live.
Divida essa margem em 10 parcelas iguais (maxPositions=10).

Utilize no máximo 20 USDT de margem por posição,
equivalentes a 10% da margem total dedicada ao Monitor.

Permita até 10 posições simultâneas e somente uma
posição por contrato.

Não redistribua a margem das vagas desocupadas
entre as posições existentes.

Utilize a alavancagem vigente de cada contrato e lado
na BingX (useVenueLeverage=true), respeitando o teto
autorizado da conta, sem modificar a alavancagem
configurada na exchange.

Preserve o limite financeiro autorizado para a campanha.

CONDIÇÕES DE EXECUÇÃO

Exija spread máximo de 15 bps no livro da BingX
para novas entradas.

Avalie e admita novas entradas em até 120 segundos
após o fechamento do candle de sinal da Bybit.

Vencido esse prazo, descarte a entrada daquela barra.

Não reutilize sinais expirados.

Não permita entradas duplicadas no mesmo contrato
e fechamento.

Quando mais de uma modalidade de saída aprovada
produzir o mesmo sinal de entrada para o mesmo
contrato, respeite a política de seleção do Monitor
e não duplique a exposição.

Preserve os mecanismos existentes de reconciliação,
prevenção de duplicidade e proteção de posições.

RECURSOS COMPUTACIONAIS

Utilize 2 núcleos de CPU no Factory.

Reutilize os dados históricos e os cálculos
compartilháveis entre as variantes T8 e T16.

Avalie o sinal de entrada uma única vez por contrato
e fechamento, compartilhando a mesma observação
entre as variantes que diferem exclusivamente
na saída.

PRÉVIA DA CAMPANHA

Antes de iniciar, apresente a prévia com os itens abaixo.

- Universo de contratos.
- Período efetivo de avaliação.
- Período de aquecimento.
- Quantidade de estratégias candidatas.
- Critérios obrigatórios de aprovação.
- As três provas WhatIf configuradas.
- Executor responsável pelas provas WhatIf.
- Modalidade eliminatória ou informativa de cada prova.
- Custos simulados.
- Capital e alavancagem efetiva por backtest (1x).
- Saídas exclusivamente temporais T8 (2 horas) e T16 (4 horas).
- Conta de execução selecionada.
- Margem autorizada.
- Margem máxima por posição.
- Limite de posições simultâneas.
- Política de alavancagem do Monitor Live.
- Recursos computacionais.

Caso algum critério obrigatório não seja suportado,
informe explicitamente a incompatibilidade antes
de iniciar a campanha.

Não omita silenciosamente nenhuma prova obrigatória.
```
