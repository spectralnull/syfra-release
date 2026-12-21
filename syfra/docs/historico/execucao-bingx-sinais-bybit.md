# Sinal Bybit com execução na conta BingX

[Documentação](../README.md#histórico) · Histórico

> Registro histórico. Para o fluxo atual, consulte [execução na BingX](../operacao/operar-execucao.md#cobertura-bybit--bingx).

**Guia de implementação para os agentes de Syfra, AlgoMaker e QuantInsight · 28/11/2026.** A decisão de mercado continua usando os perpétuos lineares USDT da Bybit. Um worker Python recebe os sinais aprovados e cuida das ordens e posições em uma conta BingX de perpétuos USDT-M. O Syfra mostra a origem do sinal, a conta de execução e o estado de cada operação.

Este documento conserva a especificação de desenho da integração. Na implementação atual, o Factory prepara o modelo nativo do AlgoMaker com os sinais da QuantInsight, publica a política da campanha e o operador a autoriza para a conta BingX escolhida. Os passos atuais de cadastro, cobertura e autorização estão no [guia de execução](../operacao/operar-execucao.md).

Na versão instalada do AlgoMaker, 0.0.219, o cadastro nativo do painel oferece Bybit e Hyperliquid. A BingX tem uma API privada para ordens e conta. O adaptador proposto roda ao lado do executor paper. Painel instalado (`$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/lib/python3.11/site-packages/mm_engine/painel/office.html#L331`) · [API oficial de negociação BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md)

## 1. Arquitetura e responsabilidades

```mermaid
flowchart LR
  B["Bybit Linear · candles LAST"] --> Q["QuantInsight · Liquidity Sweep"]
  Q --> A["AlgoMaker · estratégia aprovada e decisão por fechamento"]
  A --> R["Recibo persistido e variantes elegíveis"]
  R --> P["Executor paper atual"]
  R --> E["Executor BingX · seleção, risco e ordens"]
  X["BingX · instrumentos, book e conta"] --> E
  E --> X
  P --> S["Syfra · Research, Paper e Live"]
  E --> S
```

| Ponto real do projeto | Trabalho do implementador |
| --- | --- |
| Factory e perfil Bybit (`../zustmme/factory/campaign.py`) | Preservar universo, candles, regra, validação fora da amostra e cadastro de aprovadas. O Factory pode continuar minerando todos os contratos Bybit, inclusive os que a BingX não lista. |
| Coleta e avaliação por fechamento (`../zustmme/monitor/market.py`) e regra de entrada (`../zustmme/strategy_rules.py`) | Reutilizar `Feed.signals`. Ele exige dados disponíveis no instante da decisão, avalia long e short com QuantInsight e confirma o lado pelo avaliador nativo do AlgoMaker. |
| Recibo e seleção das variantes (`../zustmme/monitor/paper.py`) | Extrair de `shared_signal` e `cycle` a publicação durável da decisão e das variantes elegíveis. Publicar antes dos testes de saldo/posição do paper. `enter` e `update_position` calculam fills sintéticos e servem ao paper. |
| Dados públicos BingX da QuantInsight (`../../quantum/quantinsight/src/quantinsight/data/providers/bingx_rest.py`) | Reutilizar `BingXNormalizedProvider` para catálogo, ticker, book e MARK de execução. Os cálculos dos pivôs e sweeps continuam na série Bybit. |
| Novo worker no repositório dos workers, hoje `zustmme` | Implementar cliente privado BingX, seleção por conta, reserva de capital, envio, conciliação e saídas. Usar um ledger próprio por ambiente e conta. Credenciais e escrita de ordens ficam no host desse serviço. |
| [Ponte do Syfra](../../src/strategies/data/bridge.ts) e [controles](../../src/strategies/control/CampaignActions.tsx) | Acrescentar estado e controle específicos da execução BingX. A ação existente **Start Factory + paper** conserva seu significado. |

**Depois que o Factory acaba**, o executor BingX já armado pode continuar acompanhando as estratégias inscritas, recebendo novos fechamentos Bybit e gerenciando posições. Uma aprovação do Factory, uma animação no Syfra ou uma atualização de página jamais deve ser usada como evento de envio de ordem.

## 2. Usar a chave mainnet já criada

1. Na gestão de API da BingX, identificar a chave e a conta de futuros USDT-M a que ela pertence. Começar com leitura de saldo, posições e ordens. Para a fase real, habilitar a permissão de negociar futuros da conta escolhida, deixar saques e transferências desabilitados e restringir a chave ao IP de saída do servidor. A BingX documenta leitura como permissão inicial de chaves novas. [Autenticação e permissões](https://github.com/BingX-API/api-ai-skills/blob/main/skills/references/authentication.md)
2. Guardar a API key e o secret no cofre do host, acessíveis ao usuário de serviço. Injetar referências ao iniciar o worker. Manter segredos, assinaturas, URLs assinadas e `listenKey` fora do Git, chat, navegador, logs e payloads do Syfra. Usar apenas um apelido local da conta para auditoria. Se o Syfra for hospedado separadamente, o backend publica uma projeção sanitizada.
3. Assinar no backend com HMAC-SHA256, parâmetros em ordem ASCII e `timestamp` Unix em milissegundos. Enviar `X-BX-APIKEY`, montar a query e sua codificação conforme o contrato da rota, verificar HTTPS, status HTTP e o `code` de negócio do JSON. Validar o assinador com vetores de teste. Confirmar com a BingX qualquer identificador de origem exigido para o cliente próprio. [Assinatura e exemplos oficiais](https://github.com/BingX-API/api-ai-skills/blob/main/skills/references/authentication.md)
4. Configurar o ambiente explicitamente. Mainnet usa `https://open-api.bingx.com`. VST, o ambiente simulado, usa `https://open-api-vst.bingx.com`. Separar configurações, identidade da conta, ledger e cursores de eventos. Desabilitar redirects para requests autenticados. Um timeout de escrita leva à conciliação na mesma conta. [Ambientes oficiais BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/references/base-urls.md)

**Pré-verificação mainnet em leitura.** Comparar relógio local e da exchange, consultar saldo USDT, posições, ordens abertas, comissões e modo de posição. Exibir se a conta corresponde ao apelido esperado e se há margem disponível ou exposição prévia. Uma resposta de saldo bem-sucedida comprova leitura. Permissão de negociação, regras da ordem e conciliação têm verificações próprias.

### Configuração e módulos propostos

O exemplo abaixo é um contrato de configuração para o novo worker. Os nomes ainda precisam ser implementados. Ele permite configurar a conexão mainnet já criada e comprovar a leitura antes da autorização da política do Factory.

```yaml
signal:
  venue: bybit
  market: linear_perpetual_usdt
  timeframe: 15m
execution:
  venue: bingx
  environment: mainnet
  mode: observe
  account_alias: bingx-principal
  api_key_ref: BINGX_API_KEY
  secret_key_ref: BINGX_API_SECRET
  required_position_mode: one_way
  enabled_symbols: []
  order_notional_cap_usdt: null
  total_exposure_cap_usdt: null
```

Em `observe`, o cliente de ordens deve recusar operações de escrita mesmo que a credencial as permita. O cadastro só pode passar a `live` com autorização do dono, contratos elegíveis, limites e conciliação íntegra. Reiniciar um worker deve restaurar a intenção persistida de operação e primeiro reconciliar a carteira. Instalações novas começam em observação.

Divisão sugerida no backend Python:

- **Publicador de sinais**, junto do Monitor atual. Produz recibos completos por fechamento e vínculos de estratégia. A falha ou lentidão da BingX não pode consumir os 30 segundos do avaliador Bybit.
- **Cliente privado BingX.** Expõe operações tipadas para ler conta, consultar ordem pelo ID do cliente, enviar entrada ou redução, cancelar e paginar fills/lançamentos. Recebe segredos por referência. As respostas padronizadas preservam IDs, horários e códigos nativos.
- **Serviço de execução e ledger.** Consome a fila sem bloquear o publicador, reserva orçamento em transação e aplica as regras das seções 4 a 6. A tarefa de saídas possui prioridade sobre novas entradas. Estado, heartbeat e erros sem segredos são publicados para o Syfra.
- **API do terminal.** Uma rota de leitura pode retornar `signalVenue`, `executionVenue`, ambiente, conta mascarada, modo, estado da conciliação e posições. Um comando autenticado de armar/desarmar deve usar revisão e ID idempotente, como o controlador paper. O backend verifica permissões e o ambiente efetivo.

## 3. Contrato entre o sinal e a execução

Criar uma fila durável de decisões. Quando o produtor grava a decisão e seus registros de elegibilidade, gravar também um evento pendente de entrega na **mesma transação**. Cada consumidor mantém seu cursor. Uma alternativa é fazer a própria tabela de decisões publicar eventos imutáveis e adicionar o vínculo persistente das variantes elegíveis. Hoje `entry_decisions` contém o recibo compartilhado. O identificador da variante escolhida para saída precisa ser preservado à parte. A lista de observações recentes enviada à interface tem retenção curta e serve à visualização.

Exemplo ilustrativo de contrato novo. Os horários representam uma barra fechada às 12:00 UTC. Os identificadores estão abreviados.

```json
{
  "schema_version": 1,
  "campaign_id": "campanha-exemplo",
  "entry_key": "regra-entrada-exemplo",
  "entry_receipt_id": "recibo-compartilhado-exemplo",
  "side_receipt_id": "decisao-long-exemplo",
  "signal_venue": "bybit",
  "signal_symbol": "BTCUSDT",
  "signal_product": "linear_perpetual_usdt",
  "price_basis": "LAST",
  "zone_source": "pivot_proxy",
  "perspective": "as_known",
  "bar_end_ms": 1795867200000,
  "available_at_ms": 1795867206500,
  "valid_until_ms": 1795867266500,
  "side": "long",
  "eligible_strategies": [
    {"strategy_id": "BTCUSDT:wick_sweep_t8", "hold_bars": 8},
    {"strategy_id": "BTCUSDT:wick_sweep_t16", "hold_bars": 16}
  ]
}
```

- **Decisão.** Só um lado confirmado simultaneamente pela QuantInsight e pela estratégia nativa pode gerar intenção. `FAIL`, `UNAVAILABLE`, ambiguidade ou campanha divergente geram diagnóstico. Guardar as duas decisões originais e suas evidências na origem. Incluir no vínculo persistente a versão da regra e da listagem, o horário da inscrição e as métricas exatas de seleção.
- **Validade.** O perfil atual dá à avaliação até **30 s após o fechamento**. O recibo emitido tem TTL de **60 s** e o paper também restringe o uso da barra aos primeiros **60 s após o fechamento**. Conferir os dois limites novamente imediatamente antes do envio. No exemplo, a barra deixa de permitir uma nova entrada depois das 12:01:00, mesmo que o recibo seja válido por mais alguns segundos. Uma ordem já enviada continua em conciliação.
- **Variantes.** Filtrar as aprovadas e autorizadas para aquela conta. Entre variantes elegíveis para o mesmo contrato e fechamento, usar o ranking atual de PF líquido exato e, em empate, o ID da estratégia. Gravar uma única vencedora, lado e duração. Um único recibo usado por t8 e t16 pode gerar **no máximo uma entrada por conta e contrato nesse fechamento**, inclusive se os serviços reiniciarem. Não iniciar uma segunda tentativa pela outra variante por causa de um ACK atrasado.
- **Inscrição.** Armar uma conta ou retomar a execução fixa um novo marco UTC. O primeiro fechamento elegível vem depois desse marco. Ao trocar campanha, bloquear entradas da seleção anterior e honrar saídas das posições existentes. Fechar o navegador deve ser irrelevante. O produtor de sinais precisa ter ciclo de vida definido enquanto houver consumidores, mesmo se o paper for pausado.

## 4. Contratos, preço e capital entre corretoras

Construir um registro versionado `identidade Bybit → identidade BingX`. Cruzar produto linear perpétuo, ativo econômico, unidade de preço e quantidade, multiplicador, moeda de liquidação USDT, identificador e vigência da listagem. Exemplo simples: `BTCUSDT → BTC-USDT`. Validar tokens com prefixo `1000`, renomeações, relistagens e homônimos. Excluir do live qualquer par sem equivalência inequívoca e mostrar a razão no Syfra. Uma estratégia desse contrato continua aparecendo no Factory.

Buscar os metadados atuais de contratos e regras de negociação BingX. Conferir os indicadores de abertura e fechamento por API, precisão e incremento aplicáveis, quantidade mínima e nominal mínimo. Interpretar flags textuais explicitamente. Usar `Decimal`, preservar os valores brutos e a versão do mapeamento na ordem. A quantidade de uma ordem USDT-M e a profundidade usam a unidade do ativo do contrato. Para BTC-USDT, `quantity=0.002` representa 0,002 BTC. Aplicar uma única conversão documentada para contratos agrupados. [Instrumentos, regras e profundidade BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-market/api-reference.md)

**Admissão de uma entrada.** O recibo Bybit fornece o horário da decisão, o preço de referência e a identidade da listagem. Capturar bid e ask BingX com horários de evento e de recebimento. Calcular o limite da IOC a partir do melhor ask para compra ou do melhor bid para venda. Verificar idade da cotação, slippage e profundidade até o limite para a quantidade pretendida. Registrar o spread do livro da BingX por tentativa. Valores acima de 5 bps geram um aviso. Se a pesquisa especificar um teto do livro BingX para as entradas da campanha, vincular esse valor à autorização e recusar a entrada quando o spread medido exceder o teto. As saídas de redução independem desse teto. Registrar o motivo de cada recusa. O desvio entre o preço BingX e o fechamento Bybit serve para análise posterior.

**Dimensionamento.** O Factory usa por padrão 1.000 USDT por backtest e 250 USDT de nominal por entrada. O dimensionamento da estratégia no AlgoMaker define o nominal. O preset publica os tetos de exposição e de ordem, o máximo de posições e os controles de preço. O operador autoriza esses termos na conta. O executor limita o valor autorizado à margem disponível observada naquele instante. Reservar o orçamento entre sinais concorrentes, descontando ordens abertas e custos. Quantidade em moeda base = nominal autorizado ÷ preço BingX de referência, arredondada para baixo conforme a regra BingX. Por exemplo, 250 USDT a 100.000 USDT/BTC correspondem a 0,0025 BTC antes dos limites da praça. Se a quantidade final ficar abaixo do mínimo, registrar a recusa. O teto de drawdown de 20% na seleção OOS é uma métrica histórica. Um disjuntor live exige métrica, referência de patrimônio, limites e ação definidos pelo dono.

**Proteção do preço.** Definir se o adaptador usa mercado ou limite executável IOC, caso essa combinação seja suportada e validada para o contrato. Um filtro sobre o último book reduz exposição a preços ruins, mas uma ordem a mercado pode preencher além do desvio observado. Para um limite rígido de preço, expressá-lo na ordem e admitir fill parcial ou ausência de execução. Nenhum retry de entrada pode estender a janela original.

## 5. Cliente da BingX e ciclo de ordem

Para a primeira versão, propor **USDT-M, modo one-way e uma posição gerenciada por contrato e conta**. Consultar o modo real antes de armar. Uma conta em hedge ou com posições manuais conflitantes requer decisão operacional separada. Uma subconta dedicada, quando disponível, facilita identificar a exposição do robô. O adaptador não deve mudar silenciosamente modo, margem ou alavancagem de uma conta já em uso.

| Intenção | `side` | `positionSide` | `reduceOnly` |
| --- | --- | --- | --- |
| Abrir long | BUY | BOTH | Omitir |
| Encerrar long | SELL | BOTH | true |
| Abrir short | SELL | BOTH | Omitir |
| Encerrar short | BUY | BOTH | true |

A matriz vale para o modo one-way da rota de ordens USDT-M. No modo hedge, o contrato da API usa LONG/SHORT e tem regras diferentes para redução. Se a conta não satisfizer a política implementada, exibir o modo observado e bloquear novas entradas. [Ordens e modo de posição](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md)

| Finalidade | Interface REST consultada |
| --- | --- |
| Instrumento e cotação | `GET /openApi/swap/v2/quote/contracts`, `GET /openApi/swap/v1/tradingRules`, `GET /openApi/swap/v2/quote/bookTicker` ou `GET /openApi/swap/v2/quote/depth` |
| Saldo, posição e taxa da conta | `GET /openApi/swap/v3/user/balance`, `GET /openApi/swap/v2/user/positions`, `GET /openApi/swap/v2/user/commissionRate` |
| Modo de posição | `GET /openApi/swap/v1/positionSide/dual` |
| Validar parâmetros, enviar, consultar, cancelar | `POST /openApi/swap/v2/trade/order/test`, `POST`, `GET` e `DELETE /openApi/swap/v2/trade/order` |
| Pendências, fills e histórico | `GET /openApi/swap/v2/trade/openOrders`, `GET /openApi/swap/v2/trade/allFillOrders`, histórico paginado `GET /openApi/swap/v2/trade/fillHistory` |
| Lançamentos da conta | `GET /openApi/swap/v2/user/income`, com filtro `FUNDING_FEE` para reconciliação de funding |

Validar parâmetros, limites, janelas e paginação **por rota**. Por exemplo, a consulta de fills por intervalo usa `tradingUnit=COIN`, `startTs` e `endTs`. Tratar números de ordem, transação e trade como identificadores textuais até o frontend. [Mercado](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-market/api-reference.md) · [Conta e funding](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-account/api-reference.md) · [Ordens e execuções](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md)

**Persistência e idempotência.** Um banco transacional no executor mantém, no mínimo, configuração da conta por ambiente, inscrição da estratégia, recibo de origem, intenções de ordem, reservas de exposição, ordens, fills, posições atribuídas, lançamentos de funding e cursores de conciliação. Gravar valores monetários como decimais exatos. Aplicar unicidade na origem e no destino.

| Registro | Chave ou regra |
| --- | --- |
| Entrada | Restrição por ambiente, conta, identidade do instrumento e fechamento. Vincular à campanha, variante vencedora e ao recibo da Bybit. Preservar a reserva até resolver respostas ambíguas. |
| Ordem de entrada/saída | Gerar `clientOrderId` determinístico a partir da intenção, finalidade e tentativa autorizada. Para MARKET/LIMIT, usar até 40 caracteres alfanuméricos minúsculos. Persistir antes de qualquer POST. O ID deve continuar recuperável após reinício. |
| Fill e funding | Deduplicar por ambiente, conta, símbolo e IDs nativos apropriados. Guardar ordem, `tradeId`, `tranId`, instante, moeda, comissão e sinal contábil. Eventos sem identificador suficiente ficam pendentes de conciliação. |

Fluxo mínimo do worker:

```text
1. Em transação, validar inscrição e política, eleger variante, criar intenção única e reservar exposição.
2. Revalidar hora, conta, posição e cotação. Marcar despacho pendente de confirmação em disco.
3. Enviar uma vez. Resposta ambígua ou crash após despacho leva ao estado DESCONHECIDA.
4. Consultar a ordem por símbolo e clientOrderId. Cruzar histórico, fills, ordens abertas e posição.
5. Aplicar fills por ID nativo. Atualizar posição e reserva em uma transação.
6. Liberar a reserva terminal somente após reconciliar a quantidade executada e o saldo remanescente.
```

Um ACK comprova recebimento. O preenchimento pode ser parcial e o cancelamento pode concorrer com o último fill. Em timeout, resposta 5xx ambígua ou ID duplicado, bloquear nova entrada naquele instrumento até resolver a tentativa anterior. Uma resposta isolada de “ordem não encontrada” pode preceder sua visibilidade nas consultas. Evitar reenvio automático por outro host. Aplicar limite de chamadas por conta e endpoint, recuo com jitter nas leituras e orçamento reservado para saídas e reconciliação. [Consulta por ID e estados REST](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md) · [Comportamento em falhas de rede](https://github.com/BingX-API/api-ai-skills/blob/main/skills/references/base-urls.md)

## 6. Saídas de 8/16 candles, recuperação e contabilidade

Persistir **`exit_due_ms = bar_end_ms + hold_bars × 900000`** ao selecionar a variante. Essa é a semântica do executor atual. Para uma entrada t8 no fechamento Bybit das 12:00 UTC, a saída vence às 14:00 UTC, inclusive se a BingX preencher a entrada às 12:00:09. Em t16, vence às 16:00 UTC. O agendador roda no servidor, inclusive quando a aba está fechada ou a Bybit perdeu o feed.

Ao vencer, reconciliar ordens e posição BingX. Se houver resto da ordem de entrada, solicitar cancelamento e acompanhar fills tardios. Reduzir com `reduceOnly` somente a exposição atribuída ao robô e confirmada na conta, descontando as reduções já em aberto. Repetir a conciliação até o saldo do robô e as ordens residuais estarem resolvidos. Exposição manual, inversão inesperada ou liquidação exigem alerta e bloqueio de novas entradas. Uma perda do stream da Bybit bloqueia sinais novos. As obrigações de saída persistem. Pausar entradas, cancelar pendências e encerrar posições são ações distintas. Se houver exposição ou ordem incerta, “Desarmar” deve passar o worker para um modo que gerencia somente reduções e conciliação. Entrar em observação pura após confirmar posição zerada e ausência de ordens do robô em aberto. Uma liquidação imediata a mercado, se oferecida, é uma ação separada e explícita do operador.

**Recuperação após queda.** Ao iniciar, manter entradas suspensas. Abrir o stream privado e colocar eventos em buffer, recuperar saldo, posições, ordens abertas, ordens locais inconclusivas, fills e funding desde o último cursor com sobreposição. Mesclar por ID, drenar o buffer e repetir a leitura de controle até convergir. A ausência de uma sequência global no fluxo exige deduplicação e reconciliação periódica. Detectar `listenKey` expirada, renovar e repetir o procedimento após desconexão. A API documenta renovação da chave de escuta e mensagens comprimidas. Normalizar os estados REST e WS, que podem ter grafias distintas. [Stream privado da BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-ws-account/api-reference.md)

**Resultado real.** Calcular preço médio e quantidade pelos fills BingX. Usar lançamentos privados para comissão, P&L realizado e funding efetivamente debitado ou creditado, e MARK BingX para exposição aberta. Reconciliar com o extrato da conta. O mesmo fato econômico pode aparecer no fill e no extrato. manter uma referência contábil única. Depósitos e retiradas alteram o saldo da conta e devem ser identificados separadamente do desempenho da estratégia. Com cobertura incompleta, exibir “pendente de conciliação” e o último horário confiável. [Saldo, posição e extrato](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-account/api-reference.md)

## 7. Syfra, operação e homologação

Na mesa **Research**, usar rótulos explícitos: **Sinal Bybit**, **Paper Bybit**, **Execução BingX · VST/Mainnet**. Exibir conta mascarada, estado da admissão, horário do último sinal, última conciliação, instrumentos mapeados e bloqueados, sinais expirados, ordens desconhecidas, fills parciais, posição, saída prevista, custos e P&L. Uma linha de atividade deve permitir seguir **recibo → variante → intenção → ordem BingX → fills → saída**. A rejeição pela BingX deve conservar o sinal Bybit e acrescentar o motivo de execução.

O worker live precisa de comando próprio para **armar a conta**, política explícita de risco publicada pelo Factory, autorização do operador e confirmação de estado observada pelo backend. Com o live desarmado, o Syfra pode continuar mostrando dados da conta em leitura. O botão paper existente conserva seu efeito atual. Configurar um único escritor por conta/ambiente, persistência mesmo com a aba fechada e alertas para saída vencida, reconciliação atrasada e perda de autenticação. Em VPS Windows, adaptar supervisão e exclusão mútua: os scripts atuais usam `systemd --user` e `fcntl`.

| Etapa | Evidência para avançar |
| --- | --- |
| 1. Fixtures e testes de contrato | Validar assinatura e tempo com segredo fictício. Testar long e short, contrato sem equivalente, token agrupado, precisão, mínimo, quote atrasada e flags de negociação. As duas variantes simultâneas produzem uma única intenção. |
| 2. Replay histórico pareado | Congelar os sinais e horários originais da Bybit. Simular o preenchimento e a saída em preços BingX posteriores à decisão, com latência, spread, profundidade disponível, taxas e funding dessa praça. Medir cobertura, diferença de preço, PF líquido e drawdown. Identificar estimativas se houver apenas candles. Os critérios da campanha são PF > 1,20 e drawdown ≤ 20%. Registrar um resultado específico para a execução BingX e os trechos indisponíveis. |
| 3. Mainnet somente leitura e observação | Usar a chave já criada para verificar conta, permissões de leitura, modo, relógio e exposição no servidor do dono. Em tempo real, gerar intenções hipotéticas, medir defasagem e motivos de bloqueio. Essa etapa envia zero ordens. |
| 4. Teste de ordem e VST | Usar a rota de teste para validar parâmetros. Exercitar em VST o percurso de entrada e saída com saldo simulado. Injetar fixtures de parcial, eventos duplicados, timeout depois de aceite, queda após persistir intenção, indisponibilidade no instante de saída e reinício com posição aberta. Conferir ausência de segunda entrada e de reversão no fechamento. VST não mede a liquidez da mainnet. |
| 5. Liberação real pelo dono | O operador escolhe a conta, revisa os limites e o alcance dos contratos publicados pelo Factory e autoriza a campanha com seu token local. Fazer a primeira operação dentro desses limites e comparar as quantidades, taxas e funding com o histórico da conta antes de ampliar cobertura. A instalação do código e a criação da chave são independentes do comando de armar. |

**Critério final de entrega.** Com a mesma sequência de barras Bybit, o Factory e o produtor devem emitir as mesmas decisões de referência. Para cada sinal elegível, deve ser possível demonstrar por que ele gerou zero ou uma entrada na conta BingX. Para cada posição real, o executor deve recuperar os fills, a variante de saída, a quantidade ainda aberta e a ação de recuperação após reinício.
