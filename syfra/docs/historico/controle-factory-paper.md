# Syfra como terminal do Factory e do Monitor paper

[Documentação](../README.md#histórico) · Histórico

> Registro histórico. Para o fluxo atual, consulte [controles do Factory e do Monitor](../arquitetura/strategy-feed.md#controle-dos-workers).

Entrega para o agente do Syfra, 28/11/2026. A mesa de pesquisa hoje é **2:research**, e a carteira fica em **3:flow**. O Syfra apresenta a pesquisa e a carteira e transmite os comandos da janela **Actions**. Os workers Python continuam responsáveis pela coleta na Bybit, pelos sinais da QuantInsight, pela avaliação do AlgoMaker e pela carteira simulada. As mudanças descritas em “Controles a implementar” e “Carteira no Monitor” são trabalho de implementação.

## O que já funciona

Conferência no Syfra `f0bb307`, com o middleware do projeto apontado para os arquivos reais em `../zustmme/.state`.

| Verificação | Resultado em 28/11 |
| --- | --- |
| `GET /api/strategies/status` | Factory concluído às 04:32:13 UTC, 514/514 contratos, 1.028 variantes testadas, 249 aprovadas e zero contratos ativos. |
| Monitor paper | Último heartbeat às 04:56:41 UTC. O executor registrou 249 estratégias aceitas. Às 14:28 UTC, o Syfra exibia `stale` e as unidades de usuário do Factory, Monitor e dashboard estavam inativas no systemd. |
| `GET /api/strategies/replay` | 1.028 avaliações arquivadas da mesma campanha, das quais 249 têm resultado `PASS`. |
| Actions | `Replay campaign` reproduz os resultados arquivados. `Pause` atua no relógio dessa reprodução. O middleware atual só oferece os dois GETs. |

A janela **Factory** anima a órbita do contrato selecionado enquanto o snapshot publica `status=running` e `active_symbols`. Para o perfil atual, o Syfra lista as variantes de saída de 8 e 16 barras do contrato. A granularidade publicada pelo escalonador é o contrato. Para indicar exatamente qual variante está em execução, o worker precisaria emitir um evento por variante.

A janela **Monitor** recebe a lista de aprovações do Factory, inclusive se o executor estiver offline. Na primeira leitura, exibe o registro existente. Em leituras seguintes da mesma campanha, uma nova aprovação gera o movimento Factory → Monitor quando as duas janelas estão visíveis, a aba está em primeiro plano e as condições de animação permitem. A lista continua correta com movimento reduzido, painéis fechados ou várias aprovações no mesmo lote. O polling local ocorre a cada cinco segundos enquanto Research está visível. O executor trabalha independentemente da aba.

Para interpretar uma linha, distinguir **aprovada no Factory**, **aceita pelo executor**, **sinal long/short** e **posição aberta**. O executor valida o identificador da campanha, a regra, a fonte, o ledger completo, os limites exatos e a estratégia nativa serializada. O status publicado informa o total aceito. Para rotular uma estratégia individual como inscrita, o executor deve publicar esse vínculo ou um recibo que o comprove. A janela recente de 15 observações cobre a carteira inteira.

**Teste de interface.** Em Chrome headless, o Syfra em modo local recebeu três snapshots de teste de uma mesma campanha. O primeiro exibiu a órbita de ETHUSDT em movimento e uma aprovação anterior de BTC. O segundo acrescentou um PASS de ETHUSDT e produziu um voo e uma linha no Monitor para `ETHUSDT / wick sweep t8`, PF 1,32. A releitura manteve duas linhas e o voo ocorreu uma única vez. O teste usou snapshots simulados em um servidor local isolado. O typecheck e os 17 testes existentes do Syfra passaram.

## Fonte e compatibilidade

- **Leitura do Syfra.** `src/strategies/data/bridge.ts` e `normalize.ts` leem `factory.json`, `monitor/status.json` e resultados arquivados em `campaigns/<campaign_id>/results/`. `SYFRA_STRATEGY_STATE_DIR` configura a raiz no servidor. A ponte já funciona com o dashboard Python desligado. Ver [guia atual do feed](../arquitetura/strategy-feed.md).
- **Worker do Factory.** No repositório irmão `zustmme`, `factory/campaign.py` captura o catálogo, escolhe os contratos, chama `strategy_rules.evaluate_pair`, vincula as entradas ao AST e chama `mm_engine.strategy.evaluator.evaluate_strategy`. `factory/ledger.py` calcula os resultados líquidos. A lista publicada em `factory.json` é incremental.
- **Executor.** `monitor/market.py` coleta candles LAST com horário de recebimento e prepara os pivôs. `monitor/paper.py` contém `matches_campaign`, `approval`, `shared_signal`, `cycle`, `enter` e `manage_positions`. A carteira persistente está em `monitor/paper.sqlite3`. O mesmo executor deve continuar como único escritor da carteira.
- **Perfil a conservar.** AlgoMaker 0.0.219, Bybit Linear, perpétuos cripto liquidados em USDT no catálogo datado, três workers do Factory. Liquidity Sweep QuantInsight em LAST de 15 minutos, fonte `pivot_proxy` para todos os contratos. A regra prioriza sobreposição de pivôs confirmados e desempata por distância à abertura. A compra exige travessia com pavio e retorno acima da zona inferior, com lógica simétrica para venda na zona superior. O painel deve identificar a fonte como **pivôs de preço**.
- **Capital e filtros.** 1.000 USDT por backtest independente e uma carteira paper compartilhada com capital inicial de 1.000 USDT. A implementação atual usa nominal de referência de 250 USDT, taxa de 5,5 bps e slippage de 2 bps por execução, com funding contabilizado. Aprovação fora da amostra exige PF líquido estritamente maior que 1,20 e drawdown máximo de até 20%, usando os valores antes do arredondamento.
- **Tempo e recibos.** Pesquisa usa dados reconciliados. Paper usa evidência conhecida no instante da decisão, fechamento UTC e prazo de 30 segundos. As variantes de saída equivalentes compartilham o mesmo `entry_receipt_id` para `(campaign_id, symbol, bar_end, entry_key)`. Conservar a validade do recibo e a revalidação antes do fill. O polling do navegador tem finalidade de exibição.

## Controles a implementar em Actions

Mostrar **Start Factory + paper** e **Pause Factory + paper** no modo local. Usar controles identificados como replay para a gravação e a demo. Ao abrir uma instalação sem primeiro snapshot, permitir que o operador escolha a fonte local e consulte o controlador. Uma falha de leitura hoje troca a interface automaticamente para demo.

| Situação ao clicar | Efeito esperado |
| --- | --- |
| Iniciar com campanha inédita ou parcial | Iniciar um único executor paper e até três workers de pesquisa. Retomar os checkpoints por símbolo da campanha parcial. O executor pode inscrever aprovações à medida que são publicadas. A primeira entrada elegível usa um fechamento posterior à inscrição. |
| Iniciar com campanha concluída | Restabelecer o executor com a carteira existente. Se o catálogo e o período de pesquisa forem os mesmos, mostrar “Pesquisa concluída · paper ativo” após confirmação. Para minerar um período novo, oferecer essa ação explicitamente e criar uma campanha e um cache datados. |
| Pausar | Persistir a intenção. O Factory para de admitir contratos, termina os já em curso, grava os resultados e confirma a pausa. O Monitor bloqueia novas entradas e continua com marcação a mercado, saídas programadas e reconciliação de funding. Exibir “Pausando” até os dois componentes confirmarem seu estado. Se o Factory já terminou, preservar “Concluído”. |
| Retomar | Reutilizar a mesma carteira e os checkpoints. Reaquecer o feed se necessário. Admitir entradas apenas a partir do primeiro fechamento elegível posterior à retomada. Um recibo da pausa continua disponível para auditoria. |
| Um componente falha | Apresentar o estado e o motivo de cada componente, inclusive se apenas um estiver ativo. Repetir a solicitação deve convergir para o estado desejado sem iniciar uma segunda instância. |

**Contrato proposto.** Manter os dois endpoints de leitura. Adicionar `GET /api/strategies/control` para disponibilidade do controlador, revisão, campanha, intenção persistida, último comando e estados observados de Factory, executor e admissão de entradas. Adicionar `POST /api/strategies/control` com `action` restrita a `start` e `pause`, `requestId` e `expectedRevision`. A geração de um novo período, se oferecida, deve ter seleção explícita do operador. Obter o diretório de estado, o modo paper e os três workers da configuração do servidor.

Uma resposta `202` confirma o recebimento do comando. O cliente acompanha a aplicação pelo GET. Repetições do mesmo ID e conteúdo retornam a operação original, inclusive após recarga. Uma aba com revisão desatualizada recebe `409` e recarrega o estado. Distinguir indisponibilidade do controlador de atraso no heartbeat do executor. Usar mesma origem, verificar Host e Origin e validar o corpo no servidor. Na instalação local, vincular o controlador ao loopback. Um build estático exige um backend de controle próprio para atuar no host dos workers.

**Mudanças no runtime.** Extrair de `ops/start.sh` uma inicialização exclusiva dos dois workers. Hoje esse script também sobe o dashboard antigo. Reutilizar ambiente do motor, afinidade de CPU, prioridade e locks existentes. O supervisor deve reconhecer um processo já ativo, reconciliar uma partida parcial e respeitar a pausa persistida após reinício.

1. Em `factory/campaign.py`, verificar a intenção antes de cada submissão ao pool. Drenar futures em andamento e publicar a revisão aplicada e `paused` ou `completed`. Retomar pelo catálogo fixado e pelo resultado persistido por símbolo.
2. Em `monitor/paper.py`, implementar a admissão de entradas junto à transação do fill. Serializar pausa e abertura de posição para que nenhum fill de **entrada** seja gravado depois da confirmação da pausa. Registrar a revisão aplicada e o fechamento de referência da retomada. Manter `manage_positions`, saídas e funding ativos, inclusive para posições de campanhas anteriores.
3. Preservar a raiz e o histórico existentes na transição. Para uma pesquisa com datas novas, versionar o catálogo e os dados por período/campanha. Hoje `factory/market.py:capture` usa `public_data/<symbol>.json.gz` e rejeita um intervalo diferente no mesmo arquivo. Publicar a campanha ativa de forma atômica e manter acessíveis os resultados, evidências e recibos anteriores. Isolar a pesquisa nova da carteira compartilhada.

## Carteira no Monitor

Ampliar a projeção em `bridge.ts`, `normalize.ts`, `types.ts` e o painel em `src/strategies/StrategyDesk.tsx`. O executor já fornece os dados abaixo em `monitor/status.json`.

| Vista | Campos a consumir |
| --- | --- |
| Carteira e posições | `initial_balance_usdt`, `cash_usdt`, `equity_usdt`, `equity_history`, `positions`, P&L realizado e em aberto. Mostrar origem paper, horário UTC e frescor. Um valor `null` deve aparecer como indisponível. |
| Execuções | `fills`, `trades` e `pending_funding_count`. Exibir estratégia, campanha, tamanho, preço, custos e funding conforme o registro. Manter posições e operações da carteira visíveis ao trocar de campanha. |
| Sinais | `observations[].bar_end`, `entry_receipt_id` e, por lado, `outcome`, `reasons`, `available_at`, `valid_until` e origem da zona. Vincular por campanha e estratégia. Exibir o motivo original para distinguir atraso no candle, dados insuficientes e ausência de rejeição por pavio. |
| Falhas | `status`, `heartbeat_at` e `errors` do executor. Um heartbeat antigo deve identificar os valores da carteira como último estado conhecido. |

Publicar apenas os campos consumidos pela interface. As ferramentas OI, CVD e funding do workspace de mercado usam séries de demonstração no Syfra atual. O caminho de execução desta campanha usa o sweep da QuantInsight.

## Aceite e troca de terminal

Executar os testes de comando em uma raiz isolada, com relógio e cotações controlados. O estado histórico de referência é a campanha `bybit-b3ed0ffa9f9e6c97-zustmme.bybit.pivot_sweep.v5-pf12`.

1. Colocar um contrato em avaliação, emitir um `PASS` e depois repetir o snapshot. Com Factory e Monitor visíveis, verificar órbita ativa, uma transferência e uma linha. Uma reprovação, uma campanha divergente ou uma leitura repetida não podem gerar uma promoção. Validar a lista com movimento reduzido.
2. Iniciar pelos controles, com e sem snapshot anterior. Confirmar uma instância de cada worker, três workers de pesquisa, heartbeat paper novo e progresso real. Fechar a aba e reabrir. O mesmo comando em duas abas não deve duplicar o saldo nem os serviços.
3. Pausar com um contrato em andamento e uma posição aberta. Verificar checkpoint, bloqueio de novos fills de entrada, saída prevista, funding e heartbeat. Forçar reinício antes da conclusão de um comando e repetir com o mesmo ID. Retomar sem negociar fechamentos ocorridos durante a pausa.
4. Testar os limites PF = 1,20 e drawdown = 20% com o outro critério satisfeito. O primeiro reprova e o segundo é aceito. Conferir que as variantes de 8 e 16 barras compartilham o recibo de entrada, preservam sua própria saída e respeitam o prazo de 30 segundos.
5. Testar campanha concluída, nova janela de pesquisa e troca de campanha com posição anterior. Conferir carteira, patrimônio, fills e histórico pelos mesmos registros antes e depois. Um erro no catálogo ou no controle precisa ficar visível em Actions.
6. Validar com o servidor de visualização antigo desligado. Conferir contadores, último heartbeat, posições e um recibo no Syfra. Adotar `/#research` como tela operacional e retirar o dashboard antigo da inicialização automática após esse aceite. Manter os arquivos e o ledger dos workers.
