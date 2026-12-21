# Take Profit por ROI da margem inicial

[Documentação](../README.md#referência) · Referência

Versão `initial-margin-roi@1`. A política é opcional. Preservar a omissão em perfis antigos mantém o caminho anterior. A decisão de entrada continua com o produtor e com o AlgoMaker. Uma saída antecipada altera a ocupação das vagas e pode alterar as admissões posteriores.

## Como configurar

Em `/pesquisa`, abra **Take Profit · ROI da margem inicial**, preencha o percentual, escolha LAST ou MARK e o modo, depois aplique ao texto. O botão de remoção retira o bloco gerado. Confira a prévia, o perfil efetivo, o destino e a revisão antes de confirmar. Exemplo de instrução para o pedido da pesquisa:

> Para T8 utilize Take Profit de 15% de ROI sobre a margem inicial pelo preço LAST ou encerramento após oito candles, o que ocorrer primeiro. Para T16 preserve exclusivamente a saída temporal.

Se uma versão anterior classificou o TP como proteção manual, use **Reavaliar pedido** no ambiente atualizado. O texto gerado pelo editor deve chegar à prévia, com ou sem WhatIf. Confira o destino, o TP em T8 e o prazo em T16. O percentual do TP não dimensiona as vagas. A prévia pede confirmação para iniciar a pesquisa. A autorização de execução Live continua separada. Uma mensagem de incompatibilidade de versão do controlador ou Monitor requer verificar o manifesto antes de prosseguir.

A política abaixo se aplica a duas variantes na mesma campanha. Use um campo `takeProfit` na raiz para uma regra padrão, ou `variants` para regras por modalidade ou identificador exato. A precedência é identificador, modalidade e padrão. Sem correspondência nem padrão o produtor conserva a saída anterior.

```json
{
  "exitPolicy": {
    "variants": {
      "t8": {
        "takeProfit": {
          "enabled": true, "type": "roi_on_initial_margin",
          "roiPct": 15, "basis": "gross", "closePct": 100, "triggerPrice": "last"
        },
        "timeExit": {"enabled": true, "bars": 8},
        "combination": "first_trigger"
      },
      "t16": {"takeProfit": {"enabled": false}, "timeExit": {"enabled": true, "bars": 16}}
    },
    "history": {"mode": "simulated_margin"}
  }
}
```

Para TP sem prazo, escreva “Utilize somente Take Profit de 7,25% de ROI sobre a margem inicial pelo preço MARK, sem saída temporal”. No contrato use `timeExit.enabled=false` e omita `bars`. Uma estratégia com saída própria por sinal continua respeitando esse sinal. Para identificar estratégias pelo nome exato, inclua uma única linha com o objeto interno, por exemplo `exitPolicy={"variants":{"BTCUSDT:setup":{"takeProfit":{"enabled":true,"roiPct":12.25}}}}`. Substitua a chave pelo identificador efetivo. Confira a modalidade selecionada no Setup. Uma chave inexistente não produz correspondência.

O interpretador confere o pedido com o perfil e rejeita divergências. ROI bruto sobre margem, retorno sobre patrimônio ou capital dedicado, variação do ativo, múltiplo de risco e valor fixo em USDT têm bases diferentes. Não combine essas unidades na mesma cláusula. A versão atual admite apenas redução total por um objetivo positivo, com saída a mercado. O controlador e o Monitor precisam publicar a revisão compatível.

## Preço e exposição

Para quantidade preenchida Q, multiplicador m, preço médio executado P e margem inicial M, o lucro teórico é M × ROI / 100. Divida esse lucro por Q × m para obter a distância. Some em LONG e subtraia em SHORT. O núcleo usa frações de decimais para arredondar o preço acima em LONG ou abaixo em SHORT, inclusive com ticks como 0,25. Um preço final não positivo é inválido.

No executor a referência vem da exposição conferida por conta, modo, ativo e lado. A margem inicial informada é usada quando coincide com o nominal linear preenchido dividido pela alavancagem efetiva. Caso contrário a origem é registrada como `fill_notional/leverage`. Preço de sinal, saldo da carteira e margem de manutenção não substituem esse valor. Um novo preenchimento da mesma entrada exige conciliar e cancelar o alvo anterior antes de redimensionar. Mudanças externas de alavancagem ou de margem inicial comparável suspendem o recálculo. Não há ajuste automático da alavancagem na corretora.

Com entrada de 100 USDT, margem de 40 USDT e ROI de 15%, o lucro bruto desejado é 6 USDT em todas as linhas.

| Alavancagem | LONG teórico | SHORT teórico |
|---|---:|---:|
| 1× | 115,00 | 85,00 |
| 2× | 107,50 | 92,50 |
| 5× | 103,00 | 97,00 |
| 10× | 101,50 | 98,50 |
| 20× | 100,75 | 99,25 |
| 50× | 100,30 | 99,70 |

O alvo é um gatilho. O preço executado, o PnL realizado e o líquido após taxas, spread, funding e slippage podem divergir. O ROI corrente exibido usa MARK. Quando o gatilho usa LAST, o ROI exibido pode cruzar o percentual em outro instante.

## Modos históricos

- `simulated_margin` usa a alavancagem da simulação. No teste com `available_equity` o Factory usa todo o patrimônio do teste independente a 1×, reservando custos e arredondando o lote. Vagas e alavancagem live continuam independentes.
- `destination_distance` usa uma fotografia explícita por símbolo e lado para aproximar somente a distância do preço. Preserva quantidade, custos e economia do teste. A fotografia é contrafactual, mesmo que tenha sido consultada hoje. Falta de referência para uma entrada invalida a avaliação. Não há consulta automática às contas nem preenchimento com valor padrão.
- Para declarar uma fotografia junto ao texto natural, acrescente a linha abaixo com seus próprios dados. Os valores são fictícios. Na API os mesmos registros ficam em `history.references`, com `history.mode="destination_distance"`.

```text
exitReferences={"BTCUSDT:long":{"leverage":10,"source":"simulado","version":"v1","observedMs":1781654400000},"BTCUSDT:short":{"leverage":5,"source":"simulado","version":"v1","observedMs":1781654400000}}
```

O inventário local detectou AlgoMaker 0.0.219. A disponibilidade dos módulos RPC depende de licença. O contrato utilizado não fornece o vínculo entre margem pós-fill, snapshots da corretora e o livro do Syfra. O Factory reutiliza os sinais do motor, o dimensionamento, os custos e a seleção existentes. A extensão fica no worker compartilhado `../zustmme/exit_policy.py` e `factory/roi_replay.py`. O hash dessa dupla identifica o cálculo. O identificador da campanha e o modelo efetivo incluem a política. A compatibilidade antiga depende das revisões reconhecidas, sem desativar verificações de integridade.

## Eventos e evidência

O relógio do detector continua sendo o fechamento da barra de sinal. Na simulação temporal, o vencimento conta desde esse fechamento. A entrada simulada ocorre em uma abertura elegível. O motor examina os extremos a partir do preenchimento. Procura candles de execução de 1 min, com LAST e MARK quando necessário. Ausência integral das séries permite o passo de 15 min. Uma lacuna parcial na série usada invalida o livro. Gaps usam a abertura. No empate na abertura vence o prazo. Em toque intrabar sem ordem observável, registra ambiguidade e usa o fim do intervalo como horário modelado. Para MARK intrabar usa o extremo LAST adverso. MFE e MAE usam observações atribuíveis à posição, sem inferir o trajeto exato da barra de saída. A liquidez passada não é comprovada. Os eventos são marcados como modelados sem profundidade.

O livro por operação preserva preços e horários, gatilho, alvo, margem, custos, funding, resultado e motivo. O spread e o slippage já incluídos nos preços não são descontados de novo. Equity marcada e drawdown usam o relógio do livro. Os filtros e `Factory.closed_net` / `whatif@1` recebem o livro líquido após as saídas. A posição ainda aberta no fim da janela permanece marcada. Não inferir uma operação encerrada.

No Paper o alvo é local e depende do processo e das cotações. O executor com livro mantém o gatilho enquanto espera BBO negociável. Em Live o SQLite registra `roi_targets` e `roi_events`. O aceite da ordem não comprova proteção. A leitura da ordem nativa precisa confirmar a identidade, direção, tipo, quantidade, gatilho e redução. Timeout exige consulta pelo identificador. Não repetir uma criação incerta. No vencimento, aguardar o cancelamento antes de reduzir o saldo. Cancelamento externo, edição da ordem, alteração de exposição e saldo residual exigem revisão. O operador pode deixar a posição sem alvo ao intervir.

## Matriz de capacidades e limites

| Caminho | Evidência desta entrega | Limite de uso |
|---|---|---|
| Contrato, manifesto e recibos | Testes do contrato, texto, estratégia específica, revisão e modos mistos | Trabalhadores desatualizados bloqueiam o fluxo. Confirmar o perfil efetivo em cada destino |
| Factory temporal, QuantInsight | V6-A com dados públicos de 15 min, replay sintético de 1 min, integração dos adaptadores de temporização e MSS | Sem profundidade passada, liquidação alavancada ou prova real de MARK intrabar |
| Nativas, composição, OCC | Simulação da saída adicional em produtor registrado e regressões dos produtores | Mantém a saída por sinal/reversão. Política única por produtor registrado, com prazo explícito ou desabilitado. Brackets exclusivos e SMA com saída própria permanecem incompatíveis |
| Importadas `.alg` | Teste por membro com revisão separada em Paper/Shadow, `exitPolicy` ou `shadowExitPolicy` em opções e `exitSlippageBps` explícito | Respeita as saídas nativas e os eventos originais. Modelo de 15 min, MARK no fechamento. Sem promoção de importação para Live |
| Monitor Paper | Simulação de toque, espera por cotação e prevenção de duplicação | Dependente do processo e da cobertura. Sem observação contínua em carteira operacional |
| Bybit e BingX Live | Codificadores testados nos dois lados com LAST e MARK. Ciclo com transporte BingX fictício e SQLite temporário | Só One-way já autorizado. Hedge, segundo bracket ou redutor incompatível bloqueados. Sem fallback local, homologação de conta, ordens ou mudanças de autorização |
| Strategy Health | Hash da referência por revisão, política, origem e intervalo | Evitar agregar revisões diferentes pelo nome do sinal |
| Shadow Portfolio | `execution.shadow_portfolio.compare(..., exit_policy=...)` com série explícita, orçamento, taxa, capacidade e saídas simuladas | Exige observações disponíveis. Avalia separadamente o filtro Health. Não reconstitui cotações ausentes |
| Research, Monitor, Setup, Executions, Strategy Chart e 5:system | Configuração, resumos e dados do lote quando disponíveis. O gráfico usa o alvo do lote selecionado e os marcadores de entrada e saída | Líquido estimado aparece se houver custos disponíveis. Travessão indica dado ausente. Sem prova visual em sessão real |

A Bybit usa ordem condicional Market com `reduceOnly`, `closeOnTrigger` e `positionIdx=0` segundo o [contrato V5](https://bybit-exchange.github.io/docs/v5/order/create-order). Na BingX a intenção é `TAKE_PROFIT_MARKET`, `positionSide=BOTH`, `reduceOnly` e fonte de gatilho explícita conforme a [referência de swaps](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md) e a [documentação da BingX](https://bingx.com/en/support/articles/18616973128975). A integração precisa confirmar na homologação a identidade de ordens derivadas, os campos devolvidos por conta e a compatibilidade da redução. Divergências devem permanecer pendentes de conciliação.

Consulte o [relatório técnico e a reprodução](../validacao/roi-validacao.md), a [cobertura por ativo](../validacao/evidencias/roi-cobertura.md) e o [registro histórico de implantação](../historico/roi-implantacao.md).
