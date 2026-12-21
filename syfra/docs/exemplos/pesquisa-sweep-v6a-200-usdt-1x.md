# Sweep V6-A · 200 USDT a 1× no Factory e 200 USDT no Monitor BingX

[Documentação](../README.md#exemplos) · Exemplos

> Este exemplo menciona uma conta Live. Confira o destino na [prévia da pesquisa](../operacao/operar-pesquisa.md#escolher-onde-executar). O texto não autoriza ordens.

Copie o bloco abaixo para o `/pesquisa`. Cada backtest na Bybit começa com 200 USDT e reinveste o saldo a 1×. No Monitor Live, os 200 USDT são divididos em 10 vagas de até 20 USDT. A BingX fornece a alavancagem vigente de cada contrato e lado.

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

Teste as duas modalidades de saída independentemente,
preservando as mesmas regras de entrada.

Para T8 utilize Take Profit de 15% de ROI bruto sobre a margem
inicial da posição pelo preço LAST ou encerramento após
8 candles de 15 minutos, o que ocorrer primeiro.

Para T16 preserve exclusivamente a saída temporal após
16 candles de 15 minutos.

Encerre 100% da posição a mercado. Sem breakeven.
Evite duplicidade entre a saída antecipada e a temporal.

No histórico, utilize simulated_margin para calcular o
alvo T8 sobre a margem inicial simulada da operação.
Use o preço de entrada simulado e a alavancagem do backtest.

No Live, calcule o alvo T8 a partir do preço médio executado
na BingX e da margem inicial efetiva de cada posição.
Mantenha o mesmo percentual de ROI para qualquer alavancagem
autorizada. Use a proteção nativa em modo One-way.
Não altere o modo de posição da conta.

Aplique as saídas antes de apurar as métricas líquidas e
executar as provas WhatIf.

DIMENSIONAMENTO DO BACKTEST

Inicie cada backtest independente com 200 USDT de capital
próprio, por contrato e modalidade de saída. Cada teste
começa com o mesmo saldo inicial e tem sua própria curva
de patrimônio.

initialCapitalUsdt=200
backtestSizing=available_equity
backtestLeverage=unleveraged

Use alavancagem de 1× no backtest para compras e vendas
nas duas modalidades de saída, T8 e T16.

Em cada entrada do backtest, utilize 100% do patrimônio
disponível para cobrir a margem inicial e reservar a taxa
de abertura. Arredonde a quantidade para baixo conforme
o lote e respeite a precisão e os mínimos do contrato.

Recalcule o nominal a cada nova entrada com base no saldo
atualizado após lucros, prejuízos, taxas, slippage e funding.
Reinvista os resultados. Não utilize nominal fixo por entrada.

Utilize a simulação de liquidação do AlgoMaker com os preços
LAST da Bybit. Registre as liquidações e inclua seus resultados
no livro usado para o Profit Factor, o drawdown e o WhatIf.

Aplique o reinvestimento integral somente ao backtest individual.
O Monitor Live segue a política de capital definida abaixo.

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

A aprovação exige o cumprimento simultâneo destes critérios.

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
como destino da execução live.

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

No Monitor Live, utilize a alavancagem vigente de cada
contrato e lado na BingX (useVenueLeverage=true).
Respeite o teto autorizado da conta. Não modifique a
alavancagem configurada na exchange. Preserve o limite
de margem por vaga e calcule o nominal pelo valor vigente.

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

Utilize 4 núcleos de CPU no Factory.

Reutilize os dados históricos e os cálculos
compartilháveis entre as variantes T8 e T16.

Avalie o sinal de entrada uma única vez por contrato
e fechamento, compartilhando a mesma observação
entre as variantes que diferem exclusivamente
na saída.

PRÉVIA DA CAMPANHA

Apresente a prévia com os itens abaixo e aguarde minha confirmação antes de iniciar.

- Universo de contratos.
- Período efetivo de avaliação.
- Período de aquecimento.
- Quantidade de estratégias candidatas.
- Critérios obrigatórios de aprovação.
- As três provas WhatIf configuradas.
- Executor responsável pelas provas WhatIf.
- Modalidade eliminatória ou informativa de cada prova.
- Custos simulados.
- Capital inicial por backtest independente.
- Alavancagem simulada, reinvestimento e modelo de liquidação.
- Modo histórico e gatilho LAST do alvo T8.
- Saída T16 exclusivamente temporal.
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
