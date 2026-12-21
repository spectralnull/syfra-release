import { mssPreset, type ResearchProfile } from './contract'

export const researchExample = `Use 1.000 USDT de capital inicial.
Use periodo de 60 dias.
Teste todos os perpétuos cripto da Bybit Linear liquidados em USDT.

Use o Liquidity Sweep da QuantInsight em candles de 15 minutos.
Para compra, procure um candle cujo pavio atravesse uma zona de liquidez inferior e que feche acima da zona.
Para venda, procure um candle cujo pavio atravesse uma zona de liquidez superior e que feche abaixo da zona.

Avalie a entrada em até 15 segundos após o fechamento do candle.
Se o prazo expirar, descarte a entrada nessa barra.

Aprove para o Monitor as estratégias com profit factor líquido > 1,20 e drawdown máximo ≤ 20% no teste fora da amostra.

Use 3 núcleos de CPU no Factory.`

export function paperResearchExample(walletId: string | null, timeframe: ResearchProfile['timeframe'] = '15m') {
  const duration = timeframe === '2h' ? '2 horas' : '15 minutos'
  return `Use o motor do AlgoMaker com o Liquidity Sweep da QuantInsight como único sinal de entrada. Analise candles fechados de ${duration} de todos os perpétuos cripto da Bybit Linear liquidados em USDT.

Para compra, exija mínima abaixo da borda inferior e fechamento acima da borda superior da mesma zona. Para venda, exija máxima acima da borda superior e fechamento abaixo da borda inferior.

Use Market Order na entrada paper. Substitua a saída por tempo por stop na mínima do candle de sweep para compra ou na máxima para venda. A partir do preço executado, fixe o alvo em 3R e o stop em 1R. Ao encerrar a posição, cancele a proteção restante. Aplique a mesma regra no backtest e no Monitor paper.

Divida a margem dedicada ao Monitor em 20 parcelas iguais. Use no máximo uma parcela por posição e até 20 posições simultâneas. Use alavancagem de 10x em todos os ativos. Para cada entrada, exija spread máximo de 15 bps no livro da Bybit. Avalie e admita a entrada até 120 segundos após o fechamento do candle. Vencido esse prazo, descarte a entrada.

Reserve os últimos 30 dias UTC completos para o teste fora da amostra. Aprove estratégias com profit factor líquido > 1,20 e drawdown máximo < 3%, após taxas, slippage e funding da Bybit.

Use 2 núcleos de CPU no Factory e a carteira paper ${walletId || 'selecionada na topbar'} como destino da execução simulada.`
}

export function occPaperExample(walletId: string | null) {
  return `Use a OCC EMA V1 da QuantInsight com QI_OCC_EMA no AlgoMaker. Analise candles LAST fechados de 15 minutos de todos os perpétuos cripto da Bybit Linear liquidados em USDT.

Calcule EMA 726 sobre abertura e fechamento. Opere LONG quando a EMA do fechamento cruzar acima da EMA da abertura e SHORT no cruzamento inverso. Use Stop and Reverse contínuo por sinal contrário confirmado, sem piramidagem, saída temporal, take profit ou stop loss.

Use 100 USDT por backtest independente e recalcule o lote com o patrimônio disponível após custos. Reserve os últimos 90 dias UTC completos fora da amostra, além dos 3.630 candles de aquecimento. Exija Profit Factor líquido > 1,20 e drawdown máximo < 10% após taxas, slippage e funding da Bybit.

Use 4 núcleos de CPU no Factory. Use somente a carteira Paper ${walletId || 'selecionada na topbar'}, com alavancagem de 1× e ordens a mercado.`
}

export function smaPaperExample(walletId: string | null) {
  return `Use a SMA Crossover Long + RSI MA da QuantInsight em candles fechados de 2h. Teste apenas BTCUSDT perpétuo da Bybit Linear.

Mantenha os parâmetros da versão 1.0.0 e a saída original. Calcule 1R como 2 ATR14 no fechamento do sinal, com alvo de 3R e breakeven em 1R. Ative o stop e o alvo no fechamento do candle seguinte.

Reserve os últimos 30 dias UTC completos para o teste fora da amostra. Encaminhe ao Monitor as estratégias com profit factor líquido > 1,20 e drawdown máximo ≤ 20%, incluindo taxas, slippage e funding.

Use a carteira paper ${walletId || 'selecionada na topbar'} como destino da execução simulada.`
}

export function mssResearchExample(venue: 'paper' | 'bingx') {
  const thesis = `Use o Market Structure Shift Independente da QuantInsight (${mssPreset}) com o perfil Balanced e confirmação no fechamento do candle. Analise candles de 15m de perpétuos USDT da Bybit Linear.

Considere apenas sinais válidos (valid=1). Abra compra com bullish_mss e venda com bearish_mss. Conte cada sinal uma vez por campanha, contrato e fechamento, inclusive após reinício.

Comece cada backtest com 100 USDT e use todo o patrimônio disponível em cada nova entrada. Reserve os últimos 30 dias UTC completos para o teste fora da amostra. Use profit factor líquido > 1,20 e drawdown máximo ≤ 20%.`
  if (venue === 'paper') return thesis + '\n\nNo destino Paper, simule as ordens do Monitor na carteira selecionada. Use a saída por tempo da variante aprovada.'
  return thesis + `\n\nNo Monitor live da BingX, use até 5 posições simultâneas. Divida a margem dedicada ao Monitor em 5 parcelas iguais e aplique a alavancagem vigente do contrato e do lado da entrada. Exija spread máximo de 15 bps no livro da BingX e admita a entrada em até 120 segundos após o fechamento do candle.`
}

export const sweepV6BingxExample = `Use Sweep V6-A da QuantInsight no AlgoMaker com candles fechados de 15m LAST de todos os perpétuos cripto USDT da Bybit Linear. Teste as saídas por tempo T8 e T16. Envie somente os sinais aprovados da V6-A ao Monitor live da BingX.

Use capital inicial de 100 USDT e nominal de 20 USDT por entrada no backtest. Reserve os últimos 30 dias UTC completos fora da amostra. Exija profit factor líquido > 1,20 e drawdown máximo < 5% após taxas, slippage e funding. Use 4 núcleos no Factory.

No Monitor da BingX, use margem fixa de 20 USDT por posição e no máximo 5 posições simultâneas. Use a alavancagem vigente por contrato e lado. Exija spread máximo de 15 bps no livro da BingX e admita a entrada em até 120 segundos após o fechamento do candle.`

export const sweepV6Example = `Use Sweep V6-A da QuantInsight em candles fechados de 15m LAST de todos os perpétuos cripto USDT da Bybit Linear. Simule T8, T16 e 3R separadamente, com stop no pavio original e alvo a 3R do fill na variante por risco.

Use 30 dias completos fora da amostra, capital inicial de 1.000 USDT e nominal por entrada de 250 USDT. Aprove com PF líquido > 1,20 e drawdown máximo ≤ 20%, sem piso de trades. Registre a memória V6-B somente em observação.

Use 3 núcleos do Factory. Execute em Paper na carteira selecionada com entrada e saída a mercado e prazo de entrada de 30 segundos.`

export const nativePaperExample = `Execute Full Mining com uma estratégia independente do catálogo nativo do AlgoMaker. Teste BTCUSDT da Bybit Linear em candles LAST fechados de 15m, somente em Paper.
Use Supertrend com período 10 e pesquise multiplicadores de 2 a 3 com passo 0,5. Entre LONG quando a saída dir cruzar acima de zero e SHORT quando cruzar abaixo de zero. Use Stop and Reverse a mercado, sem piramidagem.
Use uma janela móvel com 384 barras anteriores à decisão. Treino inicial de 30 dias, três validações de 10 dias e últimos 30 dias UTC completos para o teste final. Use 100 USDT por teste, 1×, reinvestimento e dois workers. Mostre a grade, os custos e os critérios antes de iniciar.`

export const stockPaperExample = `Prepare uma prévia de pesquisa.
Use candles LAST fechados de 15 minutos e Liquidity Sweep V6-A como único sinal.
Teste T8 com TP de 15% de ROI bruto pelo LAST e T16 temporal. Use capital de 200 USDT por backtest independente, com reinvestimento a 1×.
Mostre os instrumentos nativos de cada destino, cobertura, equivalência e exclusões. Não envie ordens reais.

Perpétuos de ações. Fonte Bybit. Destino Paper BingX. Símbolos ANTUSDT, NVDAUSDT.`

export const tradfiPaperExample = `Prepare uma prévia de pesquisa com Liquidity Sweep V6-A como único sinal em candles LAST fechados de 15 minutos.
Teste T8 e T16 temporais separadamente. Use capital de 200 USDT por backtest independente, com reinvestimento a 1×.
Simule a entrada e a saída a mercado na carteira Paper selecionada. Mostre os símbolos nativos, as classes, a cobertura e as exclusões. Não envie ordens reais.

Perpétuos TradFi. Fonte BingX. Destino Paper BingX. Símbolos AMDUSDT, XAUUSDT, CLUSDT.`
