# Arquitetura do Syfra

[Documentação](../README.md#arquitetura) · Arquitetura

O terminal React apresenta a campanha e a carteira selecionadas. No servidor local, as pontes do Vite leem o estado dos serviços e encaminham comandos aos processos Python. Factory, Monitor e executores mantêm seus próprios relógios e persistem as decisões. Fechar uma aba não interrompe esses processos.

## Do pedido à posição

```mermaid
flowchart TD
    Editor["Console /pesquisa"] --> Ponte["Ponte local de pesquisa"]
    Ponte --> Perfil["Perfil validado, revisão e destino"]
    Perfil --> Factory["Factory · avaliação e aprovação"]
    Factory --> Monitor["Monitor · sinal e recibo"]
    Monitor --> Paper["Paper · admissão e simulação"]
    Monitor --> Live["Live · autorização e admissão por conta"]
    Manual["Ordem manual confirmada"] --> Exec["Executor da conta"]
    Live --> Exec
    Exec <--> Venue["Corretora selecionada"]
    Paper --> Estado["Registros da carteira ou conta"]
    Exec --> Estado
    Estado --> Leituras["Flow, System, Health e Shadow"]
```

1. **Pedido.** O [editor](../../src/research/ResearchEditor.tsx) envia a intenção pela [ponte de pesquisa](../../src/research/server.ts). O [serviço](../../research/service.py) controla o pedido, consulta as capacidades disponíveis e confere o perfil e o destino. O [diário](../../research/journal.py) permite recuperar a solicitação pelo identificador.
2. **Campanha.** O [controlador](../../research/controller.py) integra o Syfra ao worker. O [adaptador de execução da pesquisa](../../research/worker.py) liga o perfil ao Factory e ao Monitor. O Factory publica avaliações e aprovações. O Monitor acompanha as entradas elegíveis conforme o relógio da campanha. A [ponte de estratégias](../../src/strategies/data/bridge.ts) lê o estado publicado e reconstrói o replay.
3. **Decisão.** Na rota de sinais Bybit, o [registro de sinais](../../execution/signal_outbox.py) persiste recibos por campanha, símbolo, fechamento e regra. Em Paper, a carteira simula os preenchimentos. Em Live, a [política da campanha](../../execution/campaign_policy.py) e o [executor](../../execution/engine.py) verificam autorização, destino e limites da conta. Uma estratégia aprovada pode ficar sem posição. Veja [como investigar o sinal](../operacao/operar-execucao.md#sinais-das-estratégias).
4. **Conciliação.** O [worker de execução](../../execution/worker.py) processa comandos e ciclos da conta. A [persistência](../../execution/store.py) conserva o histórico de execução. A [ponte de execução](../../src/execution/bridge.ts) consulta o destino selecionado. Compare o horário do recibo com o da ordem e dos preenchimentos antes de interpretar os totais exibidos.

Em **Bybit → BingX**, mantenha separadas a fonte do sinal, a referência de alavancagem e a série de execução da carteira. A falta do histórico de execução pode deixar o [replay BingX](../validacao/paridade-bingx.md) pendente sem impedir a mineração na Bybit. Para universos com outras fontes, consulte o [contrato de perpétuos e TradFi](../referencia/perpetuos-de-acoes.md#rotas-e-limites).

## Mapa do código

| Responsabilidade | Onde começar | Limite |
| --- | --- | --- |
| Inicialização, navegação e janelas | [Launcher](../../bin/syfra), [entrada React](../../src/main.tsx), [shell](../../src/shell/), [workspace](../../src/workspace/), [fontes tipográficas](../../public/fonts/) | Estado visual e atalhos do navegador. A seleção de uma conta não concede autorização. |

| API local | [Configuração Vite](../../vite.config.ts), [servidor](../../src/server/), [leitura Bybit](../../src/account/) | As pontes validam as requisições no servidor. Credenciais e arquivos de estado ficam no host. |
| Pesquisa e controles | [Console](../../src/research/), [estratégias](../../src/strategies/), [controles](../../src/strategies/control/), [dados](../../src/strategies/data/) | Apresentam prévia, recibo, estado observado e replay. [Contratos do feed](strategy-feed.md). |
| Compilação e integração | [Pesquisa](../../research/), [perfil](../../research/validation.py), [destino](../../research/targets.py), [composição](../../research/composition.py), [importações](../../research/imported_campaigns.py) | Compatibilidade, identidade da revisão e parâmetros efetivos. [Carteiras importadas](../referencia/alg-carteiras.md). |
| Risco e execução | [Execução](../../execution/), [alocação](../../execution/allocation.py), [ordens manuais](../../execution/tickets.py), [adaptadores](../../execution/venues.py) | Separação por conta, limites, ordens, preenchimentos e proteções. [Política de execução](../operacao/operar-execucao.md#política-publicada-pelo-factory). |
| Carteira, posições e acompanhamento | [Controles de execução](../../src/execution/), [Flow](../../src/flow/), [System](../../src/system/), [Health](../../execution/strategy_health.py), [Shadow](../../execution/shadow_portfolio.py) | Distinguir saldo observado, resultado simulado e comparação hipotética. [Health e Shadow](strategy-health.md). |
| Serviços e diagnóstico | [Controle global](../../research/power.py), [serviços](../../research/power_services.py), [coleta](../../diagnostics/), [Logs](../../src/diagnostics/) | Novos serviços participam das [confirmações de energia](../operacao/terminal.md#ligar-desligar-e-reiniciar-o-syfra). O painel permanece acessível. |
| Validação offline | [Registro](../../validation/registry.json), [planejador](../../validation/core.py), [verificadores](../../validation/checks.py), [leitor de evidências](../../src/validation/), [testes de navegador](../../tests/) | Verifica contratos sem enviar ordens. [Guia e limites](../validacao/validacao-continua.md). |

## Configuração e estado

- O [inicializador dos workers](../../research/start_worker.sh) seleciona o QuantInsight Lite em `../quantinsight-lite`. O módulo se chama `quantinsight`. [Confirme a origem](../validacao/validacao-continua.md#confirmar-a-origem-do-quantinsight-lite) antes de comparar resultados. O AlgoMaker fornece capacidades nativas conforme o catálogo e a licença disponíveis.
- No Vite, `SYFRA_STRATEGY_RUNTIME_DIR` aponta para o worker, por padrão `../zustmme`. A raiz de dados é `SYFRA_STRATEGY_STATE_DIR`, com compatibilidade para `ZUSTMME_STATE_DIR` e padrão `../zustmme/.state`. O diretório de execução vem de `SYFRA_EXECUTION_DIR` ou de `live/` nessa raiz. As integrações versionadas ficam em [research/runtime](../../research/runtime/) e [execution/runtime](../../execution/runtime/).
- Os relatórios de validação do Syfra ficam em `.state/validation/` no próprio checkout. O navegador guarda a disposição das janelas em `localStorage`. O [feed](strategy-feed.md#fonte-local) descreve os arquivos da campanha e a origem das leituras da carteira.

## Como estender

Comece pelo componente que toma a decisão. Declare as entradas, unidades, relógio, identidade da revisão e saída versionada. Localize os consumidores no [registro](../../validation/registry.json) e nos imports. Use uma capacidade compartilhada quando a regra se aplicar a diferentes estratégias ou destinos. Documente restrições do provedor no adaptador que as exige. Preserve o comportamento das revisões existentes e verifique os consumidores com as mesmas entradas.

Em Market e Macro, a [interface principal](../../src/shell/App.tsx) mostra apenas **Workspace** na área central. Essas mesas mantêm a navegação global sem um layout de janelas. Para acrescentar ferramentas, consulte o [catálogo do launcher](../../src/shell/catalog.ts), a [moldura compartilhada](../../src/workspace/WindowShell.tsx) e a [sugestão de padrão de janelas](../referencia/padrao-de-janelas.md).

Para registrar a mudança, siga o [padrão documental](../README.md#como-manter-a-documentação) e as [regras do Syfra](../../AGENTS.md).
