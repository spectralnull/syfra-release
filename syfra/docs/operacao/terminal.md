# Usar o terminal do Syfra

[Documentação](../README.md#operação) · Operação

[Instalação](#instalar-e-abrir-o-syfra) · [Mesas e comandos](#workspaces-e-comandos) · [Serviços](#ligar-desligar-e-reiniciar-o-syfra) · [Settings e Logs](#settings-e-logs) · [Factory e Monitor](#factory-e-monitor) · [Execução](#selecionar-execução)

## Instalar e abrir o Syfra

O Syfra foi criado para Linux. Para instalar a versão nativa de outro sistema, consulte [syfra-windows](https://github.com/spectralnull/syfra-release/tree/main/syfra-windows) ou [syfra-mac](https://github.com/spectralnull/syfra-release/tree/main/syfra-mac). As instruções a seguir são para Linux.

Use Linux com Node.js 22.12 ou superior, npm e Python 3.11 ou superior para a validação. Na raiz do Syfra, instale as dependências e abra o servidor de desenvolvimento.

```sh
npm ci
npm run dev
```

Abra o endereço indicado pelo Vite. `Ctrl+C` encerra o servidor em primeiro plano. A leitura dos arquivos locais funciona offline. Consultas à corretora e coleta de cotações exigem rede. Veja os [requisitos do console e dos workers](operar-pesquisa.md#instalação-e-configuração).

### Abrir pelo comando syfra

Em uma sessão gráfica com Google Chrome e systemd de usuário, instale o atalho uma vez. Inclua `~/.local/bin` no `PATH`.

```sh
mkdir -p "$HOME/.local/bin"
ln -s "$PWD/bin/syfra" "$HOME/.local/bin/syfra"
syfra
```

O [launcher](../../bin/syfra) abre **2:research → Actions**. Ele reutiliza o servidor em `localhost:5173` ou inicia `syfra-terminal.service` e aguarda a API de controle. Depois da abertura, você pode fechar o terminal.

Para encerrar apenas o painel iniciado pelo atalho, use `systemctl --user stop syfra-terminal.service`. Factory, Monitor e executores têm ciclo de vida próprio.

**Atenção.** [Desligar ou reiniciar os serviços pelo painel](#ligar-desligar-e-reiniciar-o-syfra) interrompe a gestão local de posições em todas as contas. Ordens e posições podem continuar abertas na corretora.

## Workspaces e comandos

Use as abas ou `Alt+1` a `Alt+5`. As mesas têm links diretos, como `/#market`, `/#research` e `/#flow`. A navegação retoma a última mesa usada. Se não houver uma mesa salva ou um link direto, o Syfra abre **3:flow**.

- **1:market** está vazia e exibe apenas **Workspace** na área central.
- **2:research** reúne Factory, Monitor, Setup e Actions. O comando `/pesquisa` abre o console de campanhas.
- **3:flow** abre **Positions :: constellation field** e **Wallet :: net telemetry** lado a lado, com **Signals** e **Manual trading** abaixo. Use `open wallet` para consultar a carteira live selecionada. Use `open signals` em qualquer mesa para acompanhar os sinais detectados e as avaliações Long/Short da campanha. Expanda a linha para consultar o resultado na carteira ou conta selecionada. Em Positions, compare as posições abertas na constelação por nocional e ROI. Selecione uma posição no Canvas ou no registro para consultar a origem, a estratégia, o PnL e os fills associados. `open positions` e o alias `open portfolio` abrem Positions. Use `open executions` para abrir a janela Executions. O atalho `open orders` abre a subaba **Orders** dessa janela. No launcher, pesquisar `orders` oferece o mesmo acesso. [Uso, fontes de dados e limites da janela Positions](positions-execution-field.md).
- **4:macro** também está vazia e exibe **Workspace**.
- **5:system** abre Financial, Risk, Strategy e Market. Consulte [System](system.md) para investigar saldo, risco e desempenho.

Market e Macro mantêm a navegação, o resumo da conta e o console. O launcher abre cada ferramenta na mesa correspondente. A janela **Market** de **5:system** continua disponível com `open regime`.

### Janelas e atalhos

Arraste uma barra de título sobre outra janela encaixada para trocar suas posições. Arraste os divisores para ajustar as proporções. Cada moldura oferece ações para destacar, encaixar, focar, restaurar ou fechar a ferramenta. Uma janela flutuante se move pela barra de título e se redimensiona pelo canto inferior direito. Clique nela para trazê-la à frente. Veja a [sugestão de padrão para janelas e configurações](../referencia/padrao-de-janelas.md).

Clique em **Launcher** no rodapé ou use `Ctrl+K` para pesquisar e abrir ferramentas. Abrir novamente uma ferramenta transfere a seleção para sua janela. Fechar uma janela preserva os parâmetros para a próxima abertura.

| Atalho | Ação |
| --- | --- |
| `Ctrl+K`, `Ctrl+O` ou `F2` | Abrir o launcher. |
| `Ctrl+R` | Pesquisar o histórico local de comandos. |
| `Ctrl+S` | Salvar o layout em Research, Flow ou System. |
| `↑`, `↓`, `Tab`, `Enter` na entrada | Percorrer o histórico ou as sugestões, completar e executar. |
| `↑`, `↓`, `Enter`, `Esc` no launcher | Selecionar, abrir ou fechar. |
| `Alt+1` a `Alt+5` | Ir para a mesa numerada, inclusive ao digitar um comando no rodapé. |
| `/` | Ir para a entrada de comandos. |

O emblema da serpente identifica o syfra na barra superior. A linha de comandos no rodapé começa com `>_`. Clique em `[Alt+1–5] workspace` para escolher uma mesa nas sugestões acima da entrada. Use `workspace research` para ir à pesquisa ou `open actions` para abrir diretamente a janela de controles.

| Comando | Argumentos |
| --- | --- |
| `open` | `factory`, `monitor`, `setup`, `actions`, `positions`, `wallet`, `signals`, `manual`, `orders`, `executions`, `financial`, `risk`, `strategy`, `regime`, `strategy-chart` |
| `workspace` | Nome, número ou identificação completa, como `2:research` ou `3:flow` |
| `save` | Salva a mesa atual localmente. |
| `layout` | `tile`, `float`, `focus`, `reset` |

Os comandos `save` e `layout` se aplicam a Research, Flow e System. Essas mesas mantêm seus layouts em `localStorage`. Market e Macro ignoram layouts antigos. **Reset workspace** e `layout reset` recuperam o layout padrão da mesa atual. Histórico e navegação também são locais. Sessões com armazenamento bloqueado funcionam em memória.

## Ligar, desligar e reiniciar o Syfra

Ao lado de **Settings**, o botão de energia indica a ação disponível. Cada ação abre uma confirmação com os serviços envolvidos. **Cancelar** e **Esc** fecham a janela sem executar o comando.

- **Vermelho · Desligar** interrompe as pesquisas avulsas, os supervisores, o Factory, o Monitor, os executores e o agendamento de catálogo desta instalação em todas as contas. O painel local fica disponível para religar. O ambiente Paper do Mac controla apenas Paper.
- **Verde · Ligar** restaura os serviços registrados no desligamento, respeitando pausas e campanhas concluídas. Na primeira partida sem registro, o Syfra inicia os supervisores das campanhas existentes ou um supervisor ocioso. Use **Actions → Operação** em Research para iniciar uma campanha.
- **Âmbar · Reiniciar** desliga e religa os serviços em uma operação. Fica indisponível com o Syfra desligado. Preserva campanhas e histórico. Testes avulsos interrompidos precisam de uma nova solicitação.

**Atenção na operação live.** Desligar ou reiniciar interrompe a gestão local de posições e saídas. Ordens e posições podem permanecer abertas na corretora. Ao religar, os executores podem retomar as autorizações vigentes e os pedidos pendentes. É possível revogar a autorização de uma conta mesmo com os serviços desligados. O controle preserva as configurações de início automático do systemd.

Se a operação ficar incompleta, confira os serviços indicados no próximo modal e os logs antes de repetir. O registro local `syfra-power.json` no diretório de estado preserva a lista de serviços durante a transição. Para reverter a atualização, restaure a versão anterior do painel e dos módulos de controle em conjunto, preservando o diretório de estado e os bancos. Confira os serviços e as autorizações antes de qualquer nova partida.

Para testar em isolamento, execute `python3 -B -m unittest research.tests.test_power research.tests.test_account_runtime` e `npm test`. Com Playwright e Chromium disponíveis, execute `node tests/power.browser.mjs dist` após o build para conferir as cores, cancelamentos e confirmações com a API simulada.

## Settings e Logs

A engrenagem na barra superior abre **Settings**. Selecione Paper, Bybit ou BingX para consultar a carteira e as configurações de execução. O botão de documento ao lado abre **Logs** em qualquer mesa.

Em **Logs**, filtre por nível e origem ou pesquise um ativo, uma estratégia, uma campanha ou um código. Os registros mostram o horário UTC e o motivo publicado para cada incidente. **Load older logs** inclui os registros anteriores na busca. [Coleta, histórico e diagnósticos paper](logs.md).

## Factory e Monitor

Abra **2:research**. A órbita do **Factory** representa as estratégias da campanha. Durante a mineração, ela gira mais rápido e pulsa em tons avermelhados. Ao concluir, volta ao giro suave e à cor neutra. A cada aprovação, um pequeno nó se desprende de um filamento e chega à linha da estratégia no **Monitor**. Quanto maior o Net PF, mais intensa é a cor do nó. Selecione a linha para ver os critérios de aprovação, a entrada, a saída e o último recibo na janela **Setup**.

Selecione Bybit ou BingX na topbar para operar a campanha daquela conta. As duas podem executar pesquisas e acompanhar sinais simultaneamente. Se a outra conta já estiver ativa, o `/pesquisa` informa quantas CPUs ela solicitou e pede confirmação. A alocação de cada Factory é definida no texto da sua pesquisa. [Campanhas e execução por conta](operar-execucao.md).

O cabeçalho do **Monitor** mostra quantas estratégias estão no registro de aprovadas, quantas o Factory já testou e quantos contratos ele processou do total da campanha. No replay, os contadores acompanham o ponto da reprodução.

Clique nos valores da carteira na barra superior para abrir **Positions** em **3:flow**. A barra exibe **Realized P&L** e **Open P&L** em USDT para a carteira paper ou conta live selecionada. Em paper, também apresenta o capital inicial, o patrimônio e a variação desde o capital inicial. **Last known** indica que o último saldo disponível tem heartbeat atrasado ou que a leitura falhou. A carteira inclui posições, execuções, operações encerradas, funding, sinais e histórico de patrimônio, inclusive de campanhas anteriores.

Em **2:research → Actions → Operação**, acompanhe o Factory, o Monitor e, ao selecionar live na topbar, o serviço `syfra-execution` da conta escolhida. Se a mineração terminou e só o executor está parado, a ação recupera o serviço e aproveita as estratégias já aprovadas. A janela oculta o botão de início quando os componentes já estão em funcionamento. A autorização para operar a campanha continua em **Settings → Execution** ou no recibo da pesquisa.

**Pausar Monitor** suspende novas entradas e preserva a gestão das posições abertas. Em live, **Pausar Factory** mantém a publicação de sinais pelo Monitor. Em Paper, **Pesquisa → Novo período Paper** inicia o perfil padrão com 30 dias após confirmação do intervalo UTC. Os controles precisam do runtime no repositório irmão e de uma sessão Linux com systemd de usuário. [Operar o executor](operar-execucao.md)

Para rever os resultados gravados, abra **Replay → Reproduzir campanha** e use **Pausar replay** ou **Próxima aprovação**. A estratégia passa da órbita do Factory para o registro do Monitor. Sem avaliações gravadas, o botão de reprodução fica desativado. **Voltar ao local** retorna à operação. [Uso e validação de Actions](../validacao/actions-validacao.md). [Controles, arquivos e semântica da carteira](../arquitetura/strategy-feed.md).

Digite `/pesquisa` e descreva a campanha. Selecione uma carteira Paper para usar o exemplo simulado e escolher as ordens de entrada, alvo e stop em **Ordens e alvo do Paper**. Em **Settings → /pesquisa · Agente e MCP**, escolha Codex ou Claude Code, o modelo e o MCP por URL. **Enter** envia a tese ao agente selecionado, que chama a ferramenta de pesquisa do syfra. O Factory prepara o modelo do AlgoMaker com os sinais da QuantInsight, aplica o dimensionamento da campanha e publica a política de execução. O pedido usa a carteira Paper ou a conta Bybit ou BingX da topbar, salvo se você indicar outro destino. A janela **Actions** mostra o destino, o perfil e o recibo. [Operar a pesquisa pelo console](operar-pesquisa.md).

## Selecionar execução

Abra **Settings → Execution**. Em **Paper**, crie uma carteira com seu capital inicial em USDT ou retome uma carteira existente. Em **Live · Bybit** e **Live · BingX**, conecte a conta, confira a política publicada pelo Factory e autorize a campanha com seu token local. Na rota de sinais Bybit, a fonte permanece a mesma nos três modos. Confira as [fontes dos perpétuos TradFi](../referencia/perpetuos-de-acoes.md#rotas-e-limites) no recibo da pesquisa. [Contas, política e autorização](operar-execucao.md).

Para cadastrar a **Bybit Mainnet**, abra **Settings → Execution → Live · Bybit**, informe a API key HMAC e o secret da conta Unified e clique em **Verificar e conectar**. O syfra confere a identidade, o saldo e as posições antes de salvar a conexão em observação. Você pode fazer isso com o Factory e o Monitor pausados. [Cadastro e atualização de credenciais](operar-execucao.md#conectar-a-bybit-mainnet).

Antes de iniciar uma campanha live, configure em **Settings** os saldos em USDT para o Monitor e para operações manuais na conta escolhida. Abra **3:flow → Manual trading** com `open manual` para usar a parcela manual. Em **Executions → Orders** (`open orders`), acompanhe as ordens, cancele o saldo pendente ou use **Revisar Chase** em uma ordem limite GTC manual da Bybit ou da BingX. O Chase pode reajustar uma vez ou acompanhar o livro até o limite de preço confirmado. Em **Positions → OPEN**, selecione a posição para fechar a mercado ou com limite GTC. O Chase também está disponível nas saídas limite abertas. Os fills aparecem em **Executions** e atualizam **Positions**. [Operar pela janela Manual trading](operar-execucao.md#operar-pela-janela-manual-trading).

Em **Live · Bybit**, a autorização da campanha permite escolher **Limite IOC** ou **A mercado** para as entradas do Monitor. Também é possível escrever **“Use entradas a mercado no Monitor da Bybit”** em `/pesquisa`. A ativação depende da confirmação da política para a conta selecionada. [Entradas do Monitor na Bybit](operar-execucao.md#entradas-do-monitor-na-bybit).

Em **Live · BingX**, cada sinal aprovado exige um contrato equivalente disponível na interseção das listagens do ambiente autorizado. O catálogo é atualizado a cada hora. O executor verifica a idade e a profundidade do livro BingX para dimensionar a IOC e definir seu preço limite. O livro gera um aviso nos Logs acima de 5 bps. Na pesquisa, a instrução **“Use spread máximo de 6 bps na BingX”** também limita as novas entradas automáticas da campanha. Para entrar passivamente, selecione **GTC passiva + Chase** na autorização. O fechamento Bybit fica registrado como referência do sinal. [Cobertura Bybit → BingX](operar-execucao.md#cobertura-bybit--bingx).
