# Respostas em sweeps

Use periodo de 60 dias.
Teste apenas perpétuos cripto que também existem na Bingx, liquidados em USDT.

Use o Liquidity Sweep da QuantInsight em candles de 15 minutos.
Para compra, procure um candle cujo pavio atravesse uma zona de liquidez inferior e que feche acima da zona.
Para venda, procure um candle cujo pavio atravesse uma zona de liquidez superior e que feche abaixo da zona.

Avalie a entrada em até 15 segundos após o fechamento do candle. 
Se o prazo expirar, descarte a entrada nessa barra.

Aprove para o Monitor paper as estratégias com profit factor líquido > 1,20 e drawdown máximo < 15% no teste fora da amostra.

Use 3 núcleos de CPU no Factory.
