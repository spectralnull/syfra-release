# Mineração de estratégias do AlgoMaker com Liquidity Sweep no Syfra

[Documentação](../README.md#histórico) · Histórico

> Registro histórico. Para o fluxo atual, consulte [composição de estratégias](../referencia/composicao-nativa.md).

O console interpreta a tese em linguagem livre. O Codex descobre os indicadores instalados, compõe candidatas, e o Factory treina e avalia cada combinação com o sweep obrigatório por lado. O recibo mostra a configuração efetivamente compilada. [Operação pelo console](../operacao/operar-pesquisa.md)

## Texto para a caixa de pesquisa

```text
/pesquisa
Mine estratégias nativas do AlgoMaker combinadas com o Liquidity Sweep da QuantInsight.
Use candles fechados de 15 minutos de todos os perpétuos cripto Bybit Linear liquidados em USDT.
Para compra, exija um sweep com pavio abaixo da zona inferior e fechamento acima da zona.
Para venda, exija um sweep com pavio acima da zona superior e fechamento abaixo da zona.

Gere e teste regras técnicas de entrada do AlgoMaker. Cada entrada deve ter o sweep e a confirmação da regra técnica para o mesmo lado no mesmo fechamento. Compare os resultados com uma referência que usa apenas o sweep.
Escolha as regras e os parâmetros com dados anteriores à avaliação. Reserve os últimos 60 dias UTC completos para o teste fora da amostra.
Avalie e admita a entrada até 40 segundos após o fechamento. Vencido o prazo, descarte a entrada dessa barra.
Encaminhe ao Monitor as estratégias combinadas com profit factor líquido > 1,20 e drawdown máximo < 15% fora da amostra, após taxas, slippage e funding da Bybit.

Use 3 núcleos no Factory. Use a conta BingX Mainnet selecionada na topbar como destino live, com alavancagem padrão de 10× por ativo.
```

## Contrato do Factory

1. **Regra de entrada.** Gerar candidatas a partir do catálogo nativo instalado. Para cada lado, exigir simultaneamente o recibo de sweep válido e aprovado e a expressão de entrada da candidata. Usar apenas informação disponível até a decisão. Cada candidata deve conter uma condição técnica efetiva. Incluir o sweep isolado como controle, identificado separadamente na tela. Uma primeira busca pode testar, por exemplo, fechamento acima/abaixo de uma EMA e recuperação/perda de um limiar de RSI. São exemplos de famílias a variar durante o treino.
2. **Semântica do pavio.** A zona vem de pivôs de preço confirmados do contrato e precisa ser conhecida na abertura. Na regra vigente de compra, a mínima atravessa a borda inferior e abertura e fechamento ficam acima da borda superior. Na venda, a máxima atravessa a borda superior e abertura e fechamento ficam abaixo da borda inferior. Conservar essa interpretação de rejeição por pavio e exibi-la na prévia. Uma regra que também aceite o corpo atravessando a zona constitui outra variante. Regra e composição por lado (`../zustmme/strategy_rules.py`)
3. **Treino e teste.** Definir e mostrar na prévia as datas do treino, o aquecimento de cada indicador e as datas dos 60 dias de teste. Durante o treino, avaliar as candidatas já combinadas com o sweep. Registrar famílias, parâmetros, espaço de busca, quantidade de tentativas e semente quando houver aleatoriedade. Congelar a lista antes do OOS. Separar as operações que atravessariam a fronteira entre treino e teste. Usar histórico suficiente de candles anteriores para inicializar os indicadores. Registrar por contrato a data de listagem, a cobertura e eventuais lacunas.
4. **Saídas e métricas.** Para a primeira versão, proponho manter as saídas já reproduzidas no Monitor e no executor, após 8 ou 16 candles. Publicar em cada aprovada a definição nativa integral, parâmetros, regra de saída, versão e contrato. Apurar PF e drawdown sobre o resultado líquido da Bybit, com comissões nas duas pontas, slippage e funding realizado nas liquidações atravessadas. Aplicar os dois operadores estritos antes do arredondamento. Indicar amostra de trades, resultado do controle com a mesma saída e motivo de indisponibilidade quando faltar evidência contábil. Tratar PF indefinido explicitamente. Simulação e contabilidade (`../zustmme/factory/ledger.py`)

## Integração no Syfra e no Monitor

| Ponto de alteração | Entrega |
| --- | --- |
| Perfil, manifesto, intérprete e recibo | Criar perfil versionado para mineração combinada. Incluir busca técnica, operador do DD, janela e semântica da alavancagem na prévia e na identificação da campanha. O perfil aceita até 40 s e conserva o operador solicitado para DD. Preservar a leitura dos recibos históricos. Perfil (`../zustmme/research_profile.py`) · [Validação do texto](../../research/validation.py) |
| Factory e publicação | Reusar a composição de entradas em `bind_entries`. Publicar no registro a expressão realmente testada e uma identidade estável por variante. Aplicar o mesmo critério estrito no cálculo, na revalidação de aprovações e na apresentação. Criação de candidatas (`../zustmme/factory/campaign.py`) |
| Monitor de 15m | A avaliação técnica usa os últimos 384 candles fechados e consecutivos por contrato, inclusive após reinício. Calcular o sweep uma vez por contrato/fechamento/regra de sweep. Calcular a confirmação técnica por expressão e parâmetros. Compartilhar o recibo final somente entre variantes com a mesma entrada, como duas saídas temporais da mesma regra. Distinguir sweep ausente, indicador reprovado, aquecimento incompleto e expiração. Avaliação (`../zustmme/monitor/market.py`) · Identidade e compartilhamento (`../zustmme/monitor/paper.py`) |
| Prazo de ponta a ponta | Propagar 40 s no adapter, Monitor, produtor, fila, consumidor, checagem final antes de enviar e replay. O relógio começa no fechamento UTC. Respeitar também a validade própria das evidências e as verificações de cotação. Atualizar limites fixos de 30 s e a espera do leitor no executor. Medir os instantes de recebimento do candle, cálculo, publicação, leitura e decisão de envio. [Publicação live](../../execution/signal_outbox.py) · [Executor](../../execution/engine.py) |
| Destino live e alavancagem | Fixar no pedido a identidade da conta e o ambiente BingX Mainnet selecionados. O filtro da Bybit cobre todo o universo de pesquisa. Para o envio, exigir contrato BingX equivalente, política autorizada, livro e conta válidos. A política nova publica um **teto** de 10×. Para atender ao **padrão de 10× por ativo**, distinguir na interface o valor desejado e o observado por contrato/lado. Se o requisito for executar a 10×, verificar a igualdade antes da entrada. Quando outro valor estiver configurado, mostrar o impedimento ou oferecer ajuste explícito pela conta e verificar o valor lido de volta. Mudança de margem/alavancagem na corretora merece ação própria. Manter o nominal por ordem e o capital do backtest como campos independentes. [Identidade do destino](../../research/targets.py) · [Política](../../execution/campaign_policy.py) · [Execução na BingX](execucao-bingx-sinais-bybit.md) |

## Aceite

- Em replay com candles idênticos, comparar Factory e Monitor por contrato, lado, fechamento e candidata. Com sweep válido, demonstrar duas candidatas técnicas que divergem. Com sweep reprovado, nenhuma delas entra. Com histórico insuficiente, marcar a avaliação indisponível. Repetir após reiniciar o Monitor.
- Com campanha de 40 s, evidência válida e cotações frescas, permitir admissão no fechamento + 40.000 ms e descartar no + 40.001 ms. Cobrir também um recibo que vence durante a verificação pré-envio. Repetir com uma campanha histórica de 15 s para comprovar que conserva o prazo original.
- Reprovar PF exatamente 1,20 e DD exatamente 15%. Distinguir dois valores que aparecem iguais depois do arredondamento. A prévia, a tabela de aprovações e o Monitor devem concordar.
- Mostrar contagens de candidatas, aprovações e amostra por contrato. No detalhe do sinal, identificar sweep, confirmação técnica, saída, motivo de bloqueio e destino. Testar o encaminhamento com corretora simulada, incluindo símbolo sem equivalente e alavancagem abaixo, igual e acima de 10×.
- Identificar PF e DD como métricas do backtest Bybit. Para medir desempenho de execução BingX, usar replay pareado com os mesmos recibos e custos dessa praça. [Replay de destino](../../execution/replay.py)
