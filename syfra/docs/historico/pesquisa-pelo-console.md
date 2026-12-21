# `/pesquisa` no Syfra com Codex, Factory e Monitor

[Documentação](../README.md#histórico) · Histórico

> Registro histórico. Para o fluxo atual, consulte [operação do console](../operacao/operar-pesquisa.md).

O operador envia uma tese pelo editor `/pesquisa`. O Codex chama a ferramenta MCP do syfra para preparar e iniciar a pesquisa no Factory, que usa o modelo do AlgoMaker e os indicadores da QuantInsight. A seleção da topbar define a carteira Paper ou a conta live quando o texto omite o destino. Para permitir ordens reais, o operador revisa a política publicada pelo Factory e autoriza a campanha na conta escolhida. [Guia de operação](../operacao/operar-pesquisa.md).

## Recursos do console

| Recurso | Comportamento |
| --- | --- |
| Pesquisa e acompanhamento | Factory, Monitor, Setup e o portfólio exibem a campanha, as aprovações incrementais e a carteira ou conta selecionada. |
| Controle de pesquisa | Actions informa o estado de Factory e Monitor. O controlador registra a revisão e o ID do pedido e conserva as obrigações de saída durante pausas. |
| Período | O perfil admite 1 a 365 dias UTC completos de avaliação e acrescenta quatro dias de aquecimento. Um mesmo período pode ter perfis distintos. |
| Configuração por texto | O console transmite a tese e o manifesto ao Codex. O MCP consulta os indicadores e prepara as expressões nativas solicitadas, valida o perfil e entrega o pedido ao controlador. |
| Live | A fonte dos sinais é a Bybit. A execução usa a conta Bybit ou BingX indicada no pedido. O executor da conta recebe o sinal somente sob as condições da autorização. |

## O que acontece quando termina a mineração

1. Assim que um contrato termina, o Factory salva o resultado. A lista de aprovações cresce durante a campanha. O executor revalida a campanha, os limites exatos e a estratégia. Cada nova inscrição passa a avaliar entradas a partir de um fechamento posterior elegível.
2. Ao esgotar o universo, o Factory grava o resumo final, os resultados por contrato e as evidências, publica `completed` e encerra o processo de pesquisa. A animação da campanha pode continuar com o movimento de repouso. Os estados em Actions e o número de contratos ativos indicam se há pesquisa em execução.
3. O supervisor mantém o Monitor avaliando fechamentos Bybit. Uma aprovação habilita a observação. Em paper, abrir uma posição exige um sinal válido no prazo e admissão pela carteira. Em live, o Monitor publica os sinais para o executor da conta autorizada. Sem sinal, o executor aguarda. Sem aprovadas, ele pode continuar acompanhando posições já abertas.
4. Outra rodada exige uma ação do operador. **Start Factory + paper** em uma campanha concluída mantém a pesquisa concluída e restabelece o Monitor se necessário. **New research period…** seleciona outro período. Se a campanha terminar com erros por contrato, um novo comando de início permite tentar os contratos com erro e reutilizar os resultados já válidos.

Pontos de verificação no repositório `zustmme`: `factory/campaign.py` (`schedule`, `publish`), `ops/control.py` (`dispatch`, `reconcile`) e `monitor/paper.py` (`cycle`, `approval`, `manage_positions`).

## Experiência do operador

Exemplo de entrada para o teste de aceite, incluindo a tese em linguagem livre:

```text
/pesquisa
- Capital inicial: 1000 USDT
- Bybit Linear
- Todos os ativos cripto da Bybit como universo de pesquisa
- PF > 1,2
- Drawdown máx. =< 20%
Utilize Liquidity Sweep da QuantInsight. Se o preço cair, atravessar com o pavio
um cluster inferior e fechar acima, procure compra. Na alta, aplique o inverso.
Priorize os clusters maiores e mais próximos. Use 3 núcleos de CPU.
```

O comando aceita texto na mesma linha ou colado em várias linhas. `/pesquisa` sozinho abre o editor. **Enter envia uma vez**, **Shift+Enter** insere uma quebra de linha e **Esc** fecha o editor. Ao reabrir `/pesquisa` na mesma sessão, confira o rascunho recuperado. Para preservar uma resposta em edição, minimize a janela. A colagem preserva listas, acentos, símbolos matemáticos e quebras. Em `CommandBar.tsx`, reconhecer o prefixo inteiro antes de aplicar autocompletar, histórico ou o parser atual de comandos de uma linha. O atalho global `/` também precisa permitir escrever o prefixo completo.

| Situação | Resposta esperada |
| --- | --- |
| Pedido válido, Factory disponível | Mostrar “Interpretando com Codex”, os valores efetivos e o recibo do controlador. Iniciar automaticamente. Actions acompanha os estados de Factory e Monitor, sem exigir outro clique em **Start**. |
| Falta uma escolha que altera o resultado | O Codex faz uma pergunta específica no console e mantém a solicitação pendente. A resposta completa o mesmo pedido. Até resolver, os workers continuam no estado anterior. |
| Regra, mercado ou recurso sem implementação | Identificar a cláusula sem suporte. Uma alternativa com significado diferente exige escolha explícita do operador. |
| Factory ocupado, modo demo/replay ou revisão alterada por outra aba | Mostrar o impedimento. Preservar o pedido para o operador decidir se quer retomá-lo. Evitar pausar outra pesquisa ou colocar uma nova na fila por conta própria. |
| Campanha idêntica já em andamento, pausada ou concluída | Consultar a política e os checkpoints. Se em execução, devolver seu estado. Se pausada, aplicar a retomada autorizada. Se concluída, informar “Pesquisa concluída” e assegurar o Monitor no destino da solicitação. Uma nova janela ou outro perfil pode identificar nova campanha. |

## Interpretação e perfil executável

Fornecer ao Codex um catálogo versionado das capacidades **realmente disponíveis** no worker. Cada preset deve descrever universo, sinal, fonte dos dados, parâmetros variáveis, defaults e efeitos sobre o Monitor. O adaptador valida tipos, unidades, operadores e limites antes de admitir a pesquisa. Exibir os valores explícitos e os herdados em Actions.

Para a entrada acima, o resultado esperado é Bybit Linear, todos os **perpétuos cripto liquidados em USDT** do catálogo datado, capital de **1.000 USDT por backtest**, PF líquido **estritamente maior que 1,20**, drawdown **menor ou igual a 20%**, Liquidity Sweep de **15m LAST**, três núcleos e três workers do Factory. O preset atual herda saídas de 8 e 16 barras, nominal de referência de 250 USDT, 30 dias UTC completos fora da amostra e quatro dias de aquecimento. Mostrar separadamente a carteira paper em uso e seu capital. A pesquisa pode usar uma carteira existente sem alterar seu saldo.

No preset `zustmme.bybit.pivot_sweep.v5`, “maiores e mais próximos” usa **a maior contagem de pivôs confirmados sobrepostos**, com desempate pela distância à abertura do candle. Na compra, exige travessia com o pavio e retorno acima da zona inferior, com regra simétrica para venda. Exibir **fonte: pivôs de preço**. Se o texto exigir maior *volume monetário de liquidações*, tratar isso como outra fonte. Se pedir preferência simultânea por tamanho e distância sem regra que resolva conflito, esclarecer a prioridade, salvo quando o operador estiver usando a convenção documentada do preset. Regra do worker (`../zustmme/strategy_rules.py`)

Perfil científico do exemplo com os valores padrão. O identificador histórico `start_research_and_paper` permanece no formato do perfil para preservar campanhas e checkpoints. O recibo guarda separadamente o destino Paper ou live.

```json
{
  "intent": "start_research_and_paper",
  "preset": "zustmme.bybit.pivot_sweep.v5",
  "venue": "bybit_linear",
  "symbolUniverse": "listed_crypto_usdt_perpetuals",
  "initialCapitalUsdt": 1000,
  "fixedQuoteUsdt": 250,
  "oosDays": 30,
  "entryWindowSeconds": 30,
  "minProfitFactorExclusive": 1.2,
  "maxDrawdownPctInclusive": 20,
  "factoryCpuCores": 3
}
```

O nominal por entrada (`fixedQuoteUsdt`) alimenta o `RiskConfig.fixed_quote` do AlgoMaker. Uma tese pode solicitar, por exemplo, “Use nominal por entrada de 75 USDT”. O capital inicial (`initialCapitalUsdt`) alimenta cada simulação do Factory. Os limites exatos de PF e drawdown são revalidados pelo Monitor. O número de núcleos solicitado chega à afinidade do processo e ao pool do Factory. Factory (`../zustmme/factory/campaign.py`) · Ledger (`../zustmme/factory/ledger.py`) · Monitor (`../zustmme/monitor/paper.py`) · Validador QuantInsight (`../../quantum/quantinsight/src/quantinsight/structure_flow/bybit_factory.py`).

## Caminho de execução

1. **Recepção.** A ponte local registra o texto, o UUID, a revisão e a seleção de execução ao receber `POST /api/strategies/research`. O recibo inicial confirma a entrega. O pedido pode ser acompanhado em `GET /api/strategies/research/<UUID>`.
2. **Interpretação.** O Codex recebe a tese e o manifesto do runtime pela identidade de serviço de pesquisa. Se uma cláusula exigir esclarecimento, o console mantém o mesmo pedido e registra a resposta. [Codex em modo não interativo](https://developers.openai.com/codex/noninteractive/).
3. **Preparação pelo MCP.** A ferramenta `explorar_mineracao` expõe o catálogo de indicadores e a gramática. `iniciar_pesquisa` recebe o plano composto pelo Codex. A rota local `prepare-research` constrói as variantes de 8 e 16 barras no AlgoMaker com as entradas long/short da QuantInsight. O recibo da preparação identifica motor, versão, regra e modelos. Um perfil incompatível ou um runtime sem a capacidade de preparação bloqueia o despacho.
4. **Pesquisa e publicação.** O controlador fixa a data e o perfil e usa o diário e o lock para iniciar ou retomar a campanha. O Factory usa o mesmo construtor de estratégia no backtest e publica a política de execução em `factory.json → profile.execution_policy`. Aprovações incrementais habilitam a observação pelo Monitor. Controlador (`../zustmme/ops/control.py`) · Diário e locks (`../zustmme/ops/control_state.py`).
5. **Autorização live.** Actions e o editor apresentam o recibo de pesquisa. Com uma conta live conectada, o operador revisa o teto, o nominal, os limites de preço e o alcance dos contratos publicados pelo Factory. A confirmação com o token local vincula a autorização à campanha e à conta. O executor usa a margem verificada ao autorizar e revalida as condições a cada sinal. [Política publicada pelo Factory](../operacao/operar-execucao.md#política-publicada-pelo-factory).

### Repetição, falha e isolamento

- Conservar o mesmo `requestId` nas tentativas do navegador e nas chamadas MCP associadas. Persistir o hash do pedido e o perfil resolvido. Uma repetição idêntica devolve o recibo já gravado. Reutilizar o mesmo ID com texto ou perfil conflitante deve falhar. Para correção após esclarecimento, versionar a resposta na solicitação pendente antes do despacho.
- Se Codex ou o navegador cair depois de chamar a ferramenta, consultar o diário antes de tentar de novo. Se a aceitação dos workers já ocorreu, mostrar o estado observado. Se o Codex sair sem acionar a ferramenta e não houver recibo, registrar o erro ou a pergunta pendente. O backend evita um segundo lançamento automático após ler a resposta final do modelo.
- Executar a integração sob um perfil/identidade de serviço dedicado, com ferramentas permitidas explicitamente e validação de autorização no próprio servidor MCP. O texto de pesquisa é dado de entrada. Impedir execução de comandos arbitrários, acesso a segredos das corretoras, alteração de código ou chamadas a operações live pelo interpretador. O sandbox de arquivos do CLI, sozinho, não limita os efeitos de ferramentas MCP externas. [Configuração MCP do Codex](https://developers.openai.com/codex/mcp/)
- O envio da tese inicia ou retoma o Factory e o Monitor para o destino resolvido. Uma conta Bybit ou BingX previamente armada conserva o vínculo com a campanha autorizada. Para operar uma campanha nova, o titular precisa autorizar sua política. As saídas das posições existentes permanecem sob gestão. [Operação das carteiras no Syfra](../operacao/operar-execucao.md)

## Critérios de aceite

- Colar o exemplo em várias linhas e enviar uma vez. Observar **uma** invocação lógica de início MCP, **uma** seleção de campanha e o Monitor no destino resolvido. Para live, revisar separadamente a política da campanha na conta conectada. O perfil precisa reproduzir todos os valores do exemplo e a fonte dos pivôs. Nenhum clique adicional em Start.
- Testar `1,2`, `1.000 USDT`, `=< 20%`, conflito entre limites e exigência explícita de heatmap. Perfil válido inicia. Ambiguidade produz pergunta e zero inícios até a resposta. Campo sem suporte gera diagnóstico identificável.
- Simular duplo Enter, duas abas, timeout do modelo antes e depois do despacho, saída do modelo alegando sucesso sem recibo, revisão desatualizada e reinício de um worker. Usar estado isolado e um cliente MCP de teste para provar ausência de duplicação, recuperação pelo recibo e status de falha parcial.
- Para o primeiro perfil variável entregue, exercitar capital de 2.500 USDT, PF exatamente na fronteira e drawdown exatamente no teto. Conferir a equity inicial do teste, o uso dos critérios sem arredondamento e a conservação da carteira paper. Cobrir dois perfis no mesmo dia e rejeitar fill da campanha anterior após a troca.
- Verificar que aprovação incremental chega ao Monitor antes do fim da pesquisa, que o Factory pode terminar enquanto o Monitor continua, e que `/pesquisa` não arma contas, migra autorizações live nem emite ordens reais para a nova campanha.

O terminal usa os arquivos da campanha e o diário do controlador para acompanhar os pedidos e as pausas. [Guia do feed](../arquitetura/strategy-feed.md) · [Controle do Factory e do Monitor paper](controle-factory-paper.md).
