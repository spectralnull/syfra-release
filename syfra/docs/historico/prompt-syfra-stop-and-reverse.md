# Prompt para o agente do Syfra · Stop and Reverse

[Documentação](../README.md#histórico) · Histórico

> Registro histórico. Para o fluxo atual, consulte [política Stop and Reverse](../referencia/stop-and-reverse.md).

## Missão

Implemente e valide `stop_and_reverse` como política de gestão de posição reutilizável no Syfra, no worker do Factory e no Monitor Paper. A OCC EMA V1 é o primeiro consumidor. Demonstre a independência com um segundo produtor sintético de eventos, sem EMA, QuantInsight ou AlgoMaker no núcleo da política. Entregue código, testes, documentação e evidências reproduzíveis.

**Decisão de produto.** Toda estratégia compatível deve poder declarar a política. A ativação exige que o contrato da estratégia e o perfil aprovado a selecionem. Preserve as saídas originais de MSS, SMA, Sweep, OCC SMMA e de campanhas existentes. Uma estratégia que emite sinais nos dois sentidos pode ter outra regra de saída.

**Critério de arquitetura.** Para integrar uma segunda estratégia compatível, o agente deve conseguir registrar seu produtor de eventos e declarar o suporte à política sem editar a lógica de reversão no Factory, no Monitor ou no Console. O catálogo deve distinguir saída por sinal contrário, que pode apenas zerar, de Stop and Reverse, que também solicita a nova entrada.

**Escopo desta entrega.** Factory, Monitor, Paper, `/pesquisa`, interface, persistência, distribuição e validação. Trabalhe offline com relógios, mercados e transportes simulados, em diretórios temporários. Preserve credenciais, permissões, serviços, campanhas, contas, ordens e posições. Não publique sinais Live, habilite Bybit ou BingX, envie ordens externas, reinicie serviços ou inicie uma campanha real. Documente o que faltaria para homologar cada destino Live em outra etapa.

## 1. Parta da implementação existente

Leia `AGENTS.md`, `docs/validacao/validacao-continua.md` e `docs/referencia/occ-ema-v1.md` no Syfra. Inspecione o estado efetivo dos repositórios, inclusive alterações locais e arquivos novos. Ao preparar este pedido, as referências eram Syfra `105c84c`, worker `../zustmme` em `9540e49` e QuantInsight em `0ddacc6`. Parte da implementação OCC estava fora desses commits. Registre revisões e hashes reais antes de editar. Se os caminhos mudaram, identifique os módulos efetivamente carregados.

| Área | Onde começar | O que verificar |
| --- | --- | --- |
| Sinais | `../zustmme/occ_signal.py`, `monitor/occ_market.py` do worker | QuantInsight calcula e identifica os eventos. O Factory compara o indicador `QI_OCC_EMA` avaliado pelo AlgoMaker com o replay incremental. |
| Pesquisa | `research/occ.py`, `research/service.py`, `research/validation.py`, `research/interpreter.py`, `../zustmme/research_profile.py` | Separar regras do indicador, capacidades do destino e termos efetivamente aprovados. |
| Factory | `../zustmme/factory/{occ_research,stop_and_reverse,ledger,campaign}.py` | Preservar a referência contábil `stop_and_reverse@1.0.0` e a seleção de candidatas. |
| Monitor e controle | `../zustmme/monitor/{paper,paper_orders,stop_and_reverse}.py`, `../zustmme/ops/{control,control_state}.py` | Hoje a escolha do fluxo de reversão e do histórico depende do OCC. A intenção pendente já é persistida no SQLite da carteira. |
| Consumidores | `src/research/`, `src/strategies/`, `execution/signal_tape.py`, `diagnostics/` | Conferir recibos, controles, sinais, atividade Paper, ordens, fills e resultados por contrato. |

Congele exemplos de comportamento antes da refatoração. Verifique as capacidades instaladas e licenciadas do AlgoMaker. No exemplo de referência da versão 0.0.219, o backtest nativo omitiu a segunda entrada, SHORT. Reproduza a divergência e preserve o simulador do Factory como fonte da aprovação enquanto faltar paridade. Mantenha o diagnóstico nativo identificado separadamente.

## 2. Defina um contrato comum

Implemente uma única função de decisão determinística compartilhada por Factory e Monitor. Ela recebe eventos confirmados, o estado observado da posição, as pernas pendentes e o contexto de autorização. Retorna a próxima ação e o motivo. Os adaptadores cuidam de dados, preços, ordens, persistência e confirmações. O núcleo deve funcionar sem conhecer nome de preset, exchange, indicador, timeframe ou carteira específica.

- **Evento.** Preserve o ID de origem, versão, instrumento, período, lado, fechamento UTC, disponibilidade e recebimento. Diferencie ausência de sinal, dado indisponível, aquecimento e evento confirmado. Um estado direcional persistente não gera novas entradas.
- **Intenção.** Registre o lado desejado, posição de origem, prazo de entrada e versão da política. Vincule a intenção à conta ou carteira, campanha, estratégia e contrato. Uma decisão de fechamento deve apontar para a posição que a motivou.
- **Execução.** Registre separadamente as pernas `close` e `open`, tentativas, ordens, quantidades, preenchimentos, custos e posição reconciliada. Uma ordem aceita não comprova o fechamento.

Preserve a distinção entre `exitMode=stop_and_reverse` no perfil e `paperExecution.exitMode=market` no método de execução. A primeira entrega pode usar ordens a mercado. Recuse combinações incompatíveis explicitamente. Não crie propriedades paralelas que possam contradizer o perfil já aprovado.

Use estes exemplos para verificar o interpretador. “Mantenha LONG ou SHORT até o sinal contrário e inverta a posição” solicita a política. “Feche no sinal contrário e aguarde” não autoriza reentrada. “Opere LONG e SHORT” por si só preserva a regra declarada da estratégia. Em caso de conflito, esclareça a intenção antes de compilar.

| Posição confirmada | Evento válido | Ação esperada |
| --- | --- | --- |
| Zerada | LONG ou SHORT | Avaliar admissão e abrir uma vez, se autorizado. |
| LONG ou SHORT | Mesmo lado | Manter a posição, sem aumentar o lote nem renovar o prazo. |
| LONG | SHORT | Fechar todo o LONG próprio. Após confirmação, recalcular e avaliar uma nova entrada SHORT. |
| SHORT | LONG | Fechar todo o SHORT próprio. Após confirmação, recalcular e avaliar uma nova entrada LONG. |
| Qualquer | Nenhum evento novo | Manter a gestão e reconciliar pendências. |
| Outra estratégia ou campanha | Qualquer | Preservar a posição alheia e registrar o conflito. |
| Parcial, desconhecida ou com ordem conflitante | Qualquer | Reconciliar antes de aumentar a exposição. |

**Invariante central.** Uma reversão pode terminar com a carteira zerada. Se a saída foi confirmada e a nova entrada foi recusada, registre as duas decisões e o lado efetivo. A reentrada exige autorização própria. Nunca presuma que enviar o dobro da quantidade atual produz a exposição correta.

## 3. Garanta recuperação e concorrência seguras

1. Grave a intenção e o avanço do cursor de forma atômica. Use identidades estáveis por destino, campanha, estratégia, instrumento, evento e perna. Reprocessar o mesmo evento não pode produzir efeito adicional. Preserve os IDs dos registros antigos.
2. Confirme quantidade residual zero antes de abrir o lado oposto. Em erro, fechamento parcial, resultado incerto ou intervenção manual, releia o estado e reconcilie as ordens. Preserve proteções ainda necessárias. Uma tentativa antiga nunca deve fechar uma posição nova no mesmo símbolo.
3. Após o fechamento, recalcule saldo, patrimônio, custos, margem, reservas, vagas e lote. Revalide sob o controle de concorrência existente a campanha, a carteira, o prazo, a cotação, o spread, o funding e as restrições do contrato. Não conceda uma segunda vaga temporária à reversão.
4. Pausa de admissões, expiração da entrada ou spread de entrada excessivo devem permitir a redução válida da posição própria. Respeite os controles de gestão de risco e a disponibilidade dos dados de saída. Com a entrada bloqueada, permaneça zerado. Não reutilize um sinal expirado quando a admissão voltar.
5. Defina como resolver evento mais recente durante um fechamento pendente, sinais conflitantes no mesmo instante e disputa por saldo. Garanta ordem determinística, sem substituir silenciosamente pendências. Evite reabrir um lado já superado por uma intenção confirmada mais recente.
6. Reinicie em teste antes e depois de cada gravação crítica. Para retomada após o fechamento, execute apenas a abertura ainda válida e autorizada. Se faltar evidência do fechamento, bloqueie a abertura e exponha o motivo. Preserve a gestão de posições antigas durante troca de campanha ou de carteira.

### Caso obrigatório de recuperação após uma lacuna

Na versão local, `OccHistory.observe` retorna `events[-1]` quando recebe vários cruzamentos juntos. Reproduza com o replay real da QuantInsight e uma fonte de candles simulada. Use BTCUSDT, LAST 15m, EMA 3, corte em `2026-01-01T00:00:00Z`, 15 candles anteriores com OHLC iguais a 100, volume 1. A partir do corte, use três candles com abertura 100, fechamentos 101, 97 e 105, máxima e mínima nos extremos de cada par e volume 1.

| Leitura da mesma série | Saída observada no adaptador atual |
| --- | --- |
| Um candle por vez | LONG às 00h15, SHORT às 00h30 e LONG às 00h45 UTC |
| Três candles recuperados de uma vez | Apenas LONG às 00h45 UTC |

Preserve a sequência auditável dos três eventos, seus IDs e horários, inclusive os superados e expirados. Distinga tempo de mercado de quando o Monitor teve acesso à informação. Proíba preenchimentos retroativos. A recuperação deve reconciliar a posição real com a última intenção aplicável, respeitar a validade da nova entrada e registrar o destino de cada evento anterior. Teste também quando já havia LONG antes da lacuna e quando o último sinal chega após o prazo. A paridade dos eventos não implica três ordens após a reconexão.

## 4. Separe simulação, dimensionamento e alavancagem

**Factory.** Preserve o relógio da OCC V1. Sinal confirmado no fechamento só pode ser executado na abertura LAST seguinte disponível no protocolo. Registre o último evento sem abertura posterior. Aplique funding devido sobre a exposição anterior antes da troca. Registre taxa, slippage e arredondamento por perna, sem descontar o mesmo custo duas vezes. Marque a posição final aberta e separe realizado, não realizado e custos. Falhas de cobertura devem permanecer distinguíveis de reprovação por desempenho ou ausência de trades.

**Paper.** Use cotações observáveis após a decisão e reconcilie cada perna. Calcule o novo lote com o patrimônio disponível após a saída. Teste uma reversão cujo novo lote seja diferente do anterior, uma abaixo do mínimo e outra impedida por saldo reservado.

**Alavancagem.** Mantenha 1× como referência para comparar a OCC atual. A política de reversão deve consumir o dimensionamento comum. Retire do núcleo qualquer constante de alavancagem. Expresse restrições justificadas no contrato de capacidade do simulador ou destino. Distinga alavancagem do backtest, alavancagem Paper, margem por vaga e exposição nominal. Não modifique limites de contas ou campanhas existentes.

Teste o dimensionamento Paper isolado a 1× e 10× com entradas iguais. Mostre explicitamente os parâmetros efetivos de cada ambiente. Se o simulador continuar sem margem de manutenção, limites por contrato e liquidação, declare o cenário alavancado incompleto para aprovação econômica. Nunca converta um pedido de backtest a 10× em 1× silenciosamente. A modelagem completa de liquidação e a autorização operacional de 10× são decisões separadas desta entrega.

Use como controle uma carteira Paper sintética de 100 USDT, uma vaga, preço 100, lote em passos de 0,001, mínimos compatíveis, taxa de 5,5 bps por perna e spread, slippage e funding iguais a zero. O dimensionamento comum atual reserva margem e taxa de entrada. O primeiro lote é 0,999 a 1× e 9,945 a 10×. Inverta a 99 e demonstre como a perda e as taxas alteram o lote seguinte. Este teste unitário independe da admissão de um perfil OCC a 10×.

## 5. Integre o contrato de ponta a ponta

- Publique capacidades e versões no manifesto e nos sinais de atividade do controlador e do Monitor. Use a política declarada para escolher o executor. Limite o código específico da estratégia à produção e validação de seus eventos e parâmetros.
- Antes da confirmação no `/pesquisa`, confira a compatibilidade dos processos ativos. Mantenha a verificação no momento do envio. Se houver processo antigo, indique em português qual componente precisa carregar a versão e como conferir a atualização. Preserve o pedido para retomada sem duplicação. Não faça reinício automático.
- Vincule a prévia, o recibo, o modelo compilado e o resultado à política, versão, estratégia, parâmetros, custos, destino e dependências efetivas. Inclua o novo núcleo nos hashes de proveniência e no pacote distribuído. Versione mudanças de semântica e bloqueie reuso de evidência incompatível. Preserve leitura e reprodução das campanhas antigas.
- Mostre no Console e em Signals a direção desejada e a efetiva, horários, motivo, quantidades, custos e recibos das duas pernas. Exiba, por exemplo, “LONG encerrado. SHORT recusado por spread. Posição zerada.” Diferencie simulado, histórico e observado. Não marque uma reversão como concluída só porque houve saída.
- Reutilize os controles existentes de serviços, confirmação e pausa. Preserve o painel e os avisos sobre interrupção da gestão local. Não adicione um serviço exclusivo para reversões.

## 6. Critérios de aceite e entrega

Execute primeiro a referência e depois a candidata com entradas idênticas. Registre a primeira divergência por evento, decisão, perna e saldo. Use os mesmos preços, custos e relógios para demonstrar paridade contábil. Em simulação com cotações e latências diferentes, explique as diferenças observadas.

| Ensaio mínimo | Evidência exigida |
| --- | --- |
| Carteira zerada, LONG → LONG → SHORT → LONG, entradas válidas e integrais | Cinco preenchimentos na ordem abrir, fechar, abrir, fechar, abrir. Duas operações encerradas e um LONG aberto. Repetir os mesmos IDs não adiciona preenchimentos. |
| Segundo produtor sintético, outro timeframe e IDs locais repetidos entre símbolos | Mesma função de decisão, sem dependência de OCC, sem colisão entre contratos ou carteiras e sem mudança nas estratégias legadas. |
| Falha entre pernas, reinício, duplicação, parcial, ordem rejeitada e confirmação tardia | Nenhuma abertura antes de zerar, nenhuma duplicação, motivo e saldo residual observáveis. |
| Evento novo durante a troca, pausa, prazo exato, spread, saldo, mínimos, funding e lacuna | Cada evento tem resultado ou pendência rastreável. Saída e admissão são avaliadas separadamente. |
| Duas estratégias, duas carteiras, mesmo símbolo e última vaga em disputa | Nenhum fechamento alheio, reserva dupla, vazamento de estado ou desempate dependente da ordem dos workers. |
| Perfil incompatível, processo antigo, alteração do modelo após a prévia, retomada do mesmo pedido | Bloqueio explicável antes da execução, sem campanha duplicada ou substituição silenciosa. |
| OCC V1 de referência, SMA, MSS, Sweep e histórico existente | Comparação de decisões, recibos e custos. Zero publicação da nova política na fila Live. |

Integre a cobertura ao registro comum em `validation/`. Garanta que o plano execute o ciclo completo de Factory e Monitor Paper, além dos testes de interpretação de texto. Inclua falhas e fronteiras no worker, testes de interface e validação do artefato distribuído. Use os ambientes documentados em `docs/referencia/occ-ema-v1.md`.

```bash
npm run validate -- plan --base HEAD
python3 -B -m unittest research.tests.test_occ_pipeline research.tests.test_validation
npm run typecheck
npm test
npm run validate:matrix
python3 -B -m validation run --base HEAD
```

Acrescente os comandos efetivos das suítes do worker e dos novos testes à documentação. Informe falhas, testes pulados, lacunas e o relatório sanitizado. Entregue um exemplo reproduzível do `/pesquisa`, uma linha do tempo de reversão bem-sucedida e outra de saída confirmada com reentrada recusada.

Para observação posterior, defina como contar eventos recebidos, recuperados, superados, expirados e sem decisão, fechamentos pendentes, duplicações, posição divergente e latência entre pernas. Explique como recuar bloqueando novas admissões sob decisão do operador, mantendo o gestor das posições abertas e preservando SQLite, ordens, proteções, recibos e versões necessárias para replay.

Separe no relatório correção técnica, resultado quantitativo, evidência econômica, prontidão operacional e autorização. A conclusão desta etapa exige independência demonstrada e reversões auditáveis em simulação. Não autoriza operação Live.
