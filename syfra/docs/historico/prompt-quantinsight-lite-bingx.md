# Prompt para o agente do QuantInsight Lite

[Documentação](../README.md#histórico) · Histórico

> Registro histórico. Para o fluxo atual, consulte [replay da carteira BingX](../validacao/paridade-bingx.md).

## Entrega

Implemente em `quantinsight-lite` um provedor histórico e um exportador reproduzível de dados de execução dos perpétuos lineares USDT-M da BingX. A saída deve ser consumida diretamente pelo replay de carteira do Syfra no formato vigente `bingx-execution@1`. Entregue código, testes, documentação, comandos de uso e um diagnóstico de cobertura do pedido abaixo.

Comece pela viabilidade dos dados. Identifique quais séries já existem, quais podem ser recuperadas e quais só podem ser coletadas daqui em diante. Faça o importador de arquivos históricos e a coleta incremental compartilharem a mesma normalização. Uma API de consulta isolada não completa a integração. O consumidor atual lê arquivos locais.

Trabalhe somente no repositório `quantinsight-lite`. Consulte o Syfra, o worker e o QuantInsight completo como referências de leitura. Preserve o pacote Python `quantinsight` e as interfaces vigentes. Não troque o motor pelo projeto pai.

## Pedido que motivou a integração

O pedido do Syfra identificado pelo prefixo `08506818` tem fim exclusivo em 17/12/2026 UTC. A captura de referência `8e4259412d97…` registrou 415 contratos com alavancagem LONG e SHORT, 10 vagas de até 20 USDT, orçamento de 200 USDT, entrada IOC, spread máximo inclusivo de 15 bps e prazo de admissão de 120 segundos. O diagnóstico foi `manifest.json ausente`.

Use a janela UTC de 180 dias completos `[2026-06-20T00:00:00Z, 2026-12-17T00:00:00Z)`. Os limites Unix em milissegundos são `1781913600000` e `1797465600000`. Derive as datas e o universo da captura recebida em cada execução. Os 415 contratos são uma referência de aceite, sem lista fixa no código. O aquecimento dos sinais pertence ao histórico Bybit.

O AlgoMaker continua minerando o Liquidity Sweep V6-A com LAST Bybit Linear de 15 minutos. O Factory preserva o backtest individual a 1×, o reinvestimento, os custos Bybit, PF, drawdown e WhatIf. O Syfra calcula `destination_distance` com a alavancagem congelada por contrato e lado. T8 usa ROI bruto de 15% sobre a margem inicial pelo LAST ou oito candles, o primeiro evento. T16 é exclusivamente temporal. A nova infraestrutura fornece os dados BingX para o segundo teste, o replay de carteira. Mantenha os sinais, a seleção, o dimensionamento e as decisões de execução nos consumidores existentes.

## Leia os contratos antes de implementar

- No Lite, inspecione `src/quantinsight/data/providers/bingx_rest.py` e `src/quantinsight/data/exchanges/bingx/`. Reutilize os modelos, as unidades e a normalização de livro e MARK já disponíveis.
- Para lacunas, consulte no projeto pai `../../quantum/quantinsight` o provedor de mesmo nome e `src/quantinsight/trade_flow/bingx.py`. Confira em documentação oficial e por amostragem a disponibilidade histórica de cada fonte, retenção, precisão, paginação e limites. Registre as referências e a primeira e a última observação recuperáveis.
- No worker, leia `../zustmme/destination_replay.py`, em especial `interval`, `market_dir`, `check_market` e `file_hash`. Confira `stream`, `market`, `fill`, `simulate` e `publish` em `../zustmme/factory/execution_replay.py`.
- No Syfra, leia `../syfra/research/replay_history.py`, `../syfra/research/destination.py`, `../syfra/docs/validacao/paridade-bingx.md`, `../syfra/research/tests/paridade_bingx.txt` e `../syfra/research/tests/test_destination.py`. Use os validadores reais como referência de aceite. Se houver divergência, documente a primeira incompatibilidade e preserve o contrato do consumidor instalado.

## Dados e proveniência

1. Receba explicitamente a captura imutável do Syfra em `research/distance/<sha256>.json` ou uma projeção autorizada com os metadados necessários. Valide a integridade da captura original com a serialização do worker. Preserve o vínculo opaco `binding`, o ambiente, o período e o mapeamento de cada chave Bybit em `contracts` para o símbolo BingX e a versão do par. Não recalcule o vínculo, não leia credenciais e não exponha a identidade da conta em logs. Separe os contratos de `excluded`. Não reduza o universo aos aprovados.
2. Importe, de fontes verificáveis da BingX, negócios ou eventos de LAST, MARK, melhor bid e ask com quantidade disponível de cada lado, liquidações de funding e regras de negociação vigentes. Registre o tempo do evento, a disponibilidade quando conhecida, a origem e a revisão. Diferencie histórico reconciliado de informação disponível à época. Não use dados futuros para completar uma linha anterior.
3. Verifique a unidade linear e o multiplicador de cada instrumento. Preserve tick, passo, lotes mínimo e máximo, nominal mínimo, custos de execução, manutenção e taxa de liquidação aplicáveis. Permita insumos externos documentados para custos e parâmetros de simulação. Distinga observado de modelado e explicite a validade temporal. Não invente valores, não copie taxas da Bybit e não desconte o spread duas vezes. Se uma regra de margem ou faixa de risco não puder ser representada pelo consumidor, detalhe a limitação.
4. Prepare o preenchimento histórico em blocos e uma captura prospectiva com retomada, controle de taxa, detecção de lacunas, deduplicação e reconexão. Se houver apenas candles, informe que faltam o livro, as quantidades e a sequência intrabar. Não derive bid/ask, MARK ou profundidade de OHLCV. Não replique cotações antigas com carimbos novos. Uma coleta iniciada hoje não preenche o período anterior.

## Contrato de exportação

Gere em uma raiz de estágio indicada pelo operador a árvore abaixo. Para o pedido original, o diretório é `research/bingx-replay/mainnet/2026-12-17/`. A data do diretório é o fim exclusivo.

```text
<raiz>/research/bingx-replay/<environment>/<period>/
    manifest.json
    <SIMBOLO_BYBIT>.jsonl.gz
```

O manifesto UTF-8 deve ter no máximo 4.000.000 de bytes. Use JSON compacto, sem links simbólicos. O manifesto deve incluir os campos abaixo.

| Campo | Exigência |
|---|---|
| `version`, `venue`, `marginMode` | `bingx-execution@1`, `bingx`, `isolated`. Só declare margem isolada quando compatível com o cenário documentado. |
| `environment`, `binding` | Iguais à captura fornecida. |
| `startMs`, `endMs` | Inteiros UTC do intervalo exato, início inclusivo e fim exclusivo. |
| `source`, `complete` | Origem identificável e cobertura comprovada. Use `true` somente após validar todas as séries exigidas. |
| `symbols` | Objeto indexado pelo símbolo Bybit. Cada item precisa dos campos abaixo. |

Para cada item em `symbols`, copie `symbol` nativo BingX e `version` do par exatamente da captura. Inclua `sha256` hexadecimal minúsculo dos bytes gzip finais, `bookComplete`, `lastComplete`, `markComplete`, `fundingComplete`, `maxGapMs` inteiro de 1 a 60.000 e `fundingTimes` como lista não vazia de instantes reais em ms, únicos, ordenados e dentro do intervalo. Nunca ajuste os indicadores de cobertura para forçar aprovação.

Cada linha JSON descomprimida representa uma observação conjunta. Use estes campos obrigatórios.

```text
ms, bookMs, last, mark, bid, ask, bidQty, askQty,
tick, step, minQty, maxQty, minNotional,
fee, maintenance, liquidationFee, slippageBps
```

- Use inteiros Unix em ms e decimais exatos, preferencialmente strings decimais sem perda de precisão. Rejeite valores não finitos. Preços e nominais em USDT, quantidades na unidade linear esperada pelo replay, taxas em fração e `slippageBps` em pontos-base.
- Use `ms` estritamente crescente, uma linha por instante. Valide as lacunas desde `startMs - 1` até a primeira linha, entre linhas e da última até `endMs`. Nenhuma pode superar `maxGapMs`. Preserve os eventos relevantes de preço e execução, inclusive toques rápidos de LAST e cruzamentos de MARK. O limite de 60 segundos não autoriza descartar eventos intrabar.
- Exija `0 <= ms - bookMs <= 1000`, com tempo real da cotação, e `0 < bid < ask`. Verifique quantidades não negativas, preços e regras positivos quando exigido, taxas em `[0,1)`, manutenção estritamente positiva e slippage em `[0,10000)`. Não descarte spreads acima de 15 bps ou pouca profundidade. O consumidor precisa observar as recusas.
- Inclua `funding` com sinal em fração exatamente nas linhas de `fundingTimes`, inclusive quando a taxa liquidada for zero. Não suponha uma frequência fixa. Omitir o campo nos demais instantes.
- Só inclua `leverage.long`, `leverage.short` e `leverageMs` se houver histórico autêntico conhecido até o evento. Preserve divergências para diagnóstico. A referência atual da captura é contrafactual. Nunca a replique como histórico. Omita `filledQty` sem evidência específica de execução parcial compatível com a ordem simulada.

## Segurança, escala e operação

Disponibilize comandos ou API Python para auditar cobertura, importar arquivos, coletar novos eventos, exportar e verificar. Documente exemplos reproduzíveis para uma amostra e para o universo completo. Use processamento incremental por símbolo e período, memória limitada, gzip determinístico, hashes, checkpoints e publicação atômica em estágio. Estime volume e tempo a partir de uma amostra. Se o manifesto exceder o limite, registre a incompatibilidade e preserve todos os eventos.

Entregue um relatório separado do manifesto com cobertura por ativo e campo, primeiro e último instantes, lacunas, maior intervalo, cotações vencidas, funding ausente, fontes, custos assumidos e motivos de indisponibilidade. Se faltar histórico, entregue o importador, a captura futura, os testes e o diagnóstico parcial. Não publique uma revisão incompleta como válida nem sobrescreva evidências existentes. Não escreva no estado operacional, não altere contas ou alavancagem, não envie ordens e não inicie campanhas.

## Aceite obrigatório

1. Em diretório temporário, use captura sintética compatível e ao menos dois contratos. Inclua um dia com 1.440 observações por contrato, uma por minuto, e um caso com eventos intrabar adicionais. Teste eventos simultâneos, spread igual e superior a 15 bps, profundidade insuficiente, expiração, funding positivo, negativo e zero, divergência de alavancagem e saída parcial. Compare hashes de duas exportações idênticas e de uma retomada após interrupção.
2. Prove rejeição de livro com 1.001 ms e aceitação com 1.000 ms, lacuna de 60.001 ms, timestamp duplicado, dado futuro, ausência de funding, arquivo corrompido, símbolo, versão, período, ambiente ou vínculo divergente. Inclua um contrato recém-listado sem cobertura integral e informe a limitação do formato atual.
3. Coloque a captura sintética em `<raiz-temporária>/research/distance/<sha256>.json` ao lado da árvore exportada. Rode os comandos abaixo na raiz do Syfra, com `captura` apontando para esse arquivo temporário. Confirme que o módulo veio do Lite. Registre os códigos de saída e a quantidade de linhas lidas.

```bash
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
worker="$(realpath ../zustmme)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src:$PWD:$worker:$worker/factory:$worker/monitor${PYTHONPATH:+:$PYTHONPATH}"
motor="${ALGOMAKER_PYTHON:-$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python}"
"$motor" -B -c 'import quantinsight; print(quantinsight.__file__)'
"$motor" -B -m research.replay_history "$captura"
"$motor" -B -m research.replay_history "$captura" --scan
```

4. Exija código 0 para a amostra válida e 2 para a inválida no verificador correspondente. Exercite a saída do exportador em `factory.execution_replay.simulate` com decisões Bybit sintéticas e confira admissões, saídas e custos. Um `--scan` bem-sucedido comprova leitura e consistência estrutural. A equivalência da carteira depende do replay do Syfra.
5. Apresente separadamente compatibilidade técnica, cobertura histórica real dos 180 dias e lacunas restantes. Se a cobertura real não existir, indique exatamente quais conjuntos precisam ser adquiridos ou fornecidos. A aprovação de uma amostra sintética não permite declarar o pedido real validado. O operador fará uma nova prévia no Syfra após disponibilizar os dados compatíveis.
