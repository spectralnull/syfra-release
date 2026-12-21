# Carteiras e execução no Syfra

[Documentação](../README.md#operação) · Operação

[Política da campanha](#política-publicada-pelo-factory) · [Sinais](#sinais-das-estratégias) · [Paper](#runtime-paper-e-publicador) · [Conta Live](#host-de-execução-live) · [Ordens manuais](#operar-pela-janela-manual-trading) · [Chase](#chase-order) · [Fechamento](#fechar-uma-posição-live) · [Replay](#replay-offline-com-profundidade-da-bingx)

Em **Settings → Execution**, escolha **Paper**, **Live · Bybit** ou **Live · BingX**. A seleção determina qual carteira ou conta aparece na barra superior e nas janelas **Positions** e **Executions** de **3:flow**. As decisões do AlgoMaker e da QuantInsight usam o fechamento dos perpétuos lineares USDT da Bybit nas três opções.

| Opção | Capital e operação |
| --- | --- |
| Paper | **Create** cria e seleciona um ledger com o capital informado. **Resume** seleciona um ledger existente com seu caixa, histórico e posições. A carteira antiga aparece como `default` e conserva seus 1.000 USDT de capital inicial. |
| Live · Bybit | Selecione um alias do host e use **Connect and check account**. Confira identidade, ambiente e margem disponível. Em **Política de execução · AlgoMaker**, revise a campanha, confirme a conta e use **Arm Bybit execution** com seu token local. As aprovações da campanha tornam os contratos elegíveis. |
| Live · BingX | Conecte a conta USDT-M e revise a política da campanha para esse ambiente. **Arm BingX execution** autoriza seguir a interseção atualizada das listagens. Para cada sinal Bybit, o executor verifica o contrato equivalente, as regras de negociação e a profundidade na BingX. |

O capital de cada simulação do Factory continua no perfil de pesquisa. A janela **Setup → Backtest parameters** identifica esse valor. O orçamento live é um teto sobre a exposição do robô na conta selecionada. A seleção da carteira e o reinício do navegador conservam a autorização de cada conta. Para suspender entradas, use **Disarm entries**. As saídas agendadas e a conciliação continuam até resolver a exposição. Pausar ou reproduzir uma campanha no terminal também preserva as obrigações do executor.

## Alterar as ordens de uma campanha

Em **2:research → Actions**, selecione **Pausar Monitor → Alterar entrada e saída**. Escolha os dois métodos, salve e use **Retomar Monitor**. A pausa suspende a admissão de novas entradas na campanha e na conta selecionadas. O Factory continua sua mineração. As ordens já admitidas podem executar enquanto o Monitor está pausado. A conciliação, o funding, as saídas e os stops das posições abertas continuam sob a política registrada na entrada. Sinais de barras encerradas durante a pausa expiram para essa retomada.

| Método | Comportamento |
| --- | --- |
| Market Order | Envia uma ordem a mercado conforme as condições da conta e da campanha. |
| Limite GTC | Mantém uma limite no livro até preencher ou cancelar. A validade do sinal também limita a espera de entrada. |
| IOC | Executa a quantidade disponível dentro do preço limite e cancela o restante. No Paper, a simulação usa a quantidade publicada no melhor nível observado. |
| Chase Order único | Permite um reajuste de preço. A espera para cancelar começa no envio e se renova quando o preço é reajustado. |
| Chase Order contínuo | Permite até o número de reajustes escolhido. Após o último, a ordem aguarda pelo período configurado e cancela o saldo restante. O prazo do sinal continua limitando as entradas. |

Em uma entrada live com Chase, o executor confere os fills e a margem antes de reajustar o saldo restante. Se uma entrada 3R já tiver fill parcial, o restante fica na mesma ordem até preencher ou expirar para preservar o vínculo com o stop nativo.

A escolha de saída vale para a saída por tempo ou para o take profit da tese. Se uma saída IOC ou Chase expirar sem preencher tudo, o saldo da posição permanece aberto e pode ser acompanhado em **3:flow**. O stop de proteção configurado na tese permanece em vigor. Na Bybit, a campanha 3R que exige stop anexado e tolerância explícita de slippage requer entrada limite. [Parâmetros de ordens da Bybit](https://bybit-exchange.github.io/docs/v5/order/create-order)

A edição atualiza a execução da mesma campanha. Para medir o resultado de outros parâmetros de backtest, rode uma nova pesquisa. Os controles aparecem habilitados após o supervisor, o Monitor e, no live, o executor do destino publicarem os heartbeats da versão compatível. [Instalação dos patches do runtime](operar-pesquisa.md)

Em **2:research → Actions → Operação**, a janela mostra o estado do Factory, do Monitor e do executor da conta live selecionada na topbar. Se apenas o executor BingX estiver parado, aparece **Iniciar executor BingX**. A ação recupera a unidade de usuário `syfra-execution.service` e preserva as aprovações e a revisão da campanha. O Monitor em `signals_only` continua publicando sinais da Bybit. Acompanhe separadamente o estado da unidade e a confirmação de heartbeat e conciliação da conta em Actions. Quando a conta está em observação, a autorização da campanha continua disponível em Settings ou no recibo de pesquisa.

Ao iniciar, o controlador verifica o checkout, o diretório da campanha e o ledger configurados para a unidade. Cada pedido live registra um recibo em `$SYFRA_EXECUTION_DIR/factory-start.sqlite3`. Se outro processo já começou a partida, o syfra acompanha o serviço existente. Se outra conta live ou com saídas pendentes compartilha o executor parado, Actions informa o impedimento para que o operador revise as contas antes de retomar o serviço compartilhado.

Em **3:flow → Positions**, selecione **OPEN** ou **CLOSED** e escolha uma posição para consultar valores, origem da estratégia e fills disponíveis. A barra superior exibe o P&L realizado e o P&L aberto da carteira ou conta selecionada em USDT. **Executions → Orders** reúne as ordens do syfra e as execuções da conta conciliadas pelo ID de ordem da corretora. Uma linha **Exchange · Execução confirmada** exibe a quantidade executada. Em **Detalhes**, consulte o ID e o preço médio ponderado dos fills. A quantidade pedida e a validade ficam em branco quando só há registros de execução. O comando `open orders` abre essa subaba a partir de qualquer mesa. Em campanhas Paper com métodos de ordem configurados, **Orders** exibe as ordens do simulador e **Fills** registra as execuções. Carteiras anteriores podem ter apenas fills. Os lançamentos de funding ficam em **Executions → Funding**. As abas **Fills**, **Orders**, **Funding** e **Activity** estão disponíveis em Paper e Live. No Paper, **Activity** mostra o estado e o motivo das ordens, as recusas de entrada e as execuções registradas na carteira. Expanda **Closed trades** nessa aba para consultar as operações encerradas. No Live, **Activity** traz as decisões do executor. Os sinais da estratégia continuam na janela **3:flow → Signals**. [Como interpretar o campo de execução e o registro de posições](positions-execution-field.md).

Cada conta tem sua própria conciliação. Se você abrir uma posição ou ordem pelo app da BingX, o Monitor pode operar o mesmo contrato na Bybit e outros contratos na BingX, respeitando a margem livre de cada conta e a parcela autorizada. Em modo one-way, a corretora mantém uma posição líquida por contrato. Por isso, o Monitor preserva o contrato ocupado na conta de origem. Uma ordem do próprio syfra cujo envio ou execução aguarda confirmação continua sob conciliação. Consulte o contrato e o ID da ordem em **Executions → Orders**.

Na Bybit, o syfra procura a ordem pelo identificador em tempo real e no histórico. Se ela ainda estiver sem confirmação, consulta o histórico com o filtro explícito `Cancelled,Rejected,Deactivated`. A Bybit disponibiliza esses três estados por 24 horas e limita o resultado aos 10.000 registros mais recentes do conjunto solicitado. [Histórico de ordens da Bybit](https://bybit-exchange.github.io/docs/v5/order/order-list) · [Alteração de 3 de dezembro de 2026](https://bybit-exchange.github.io/docs/changelog/v5#2026-12-03)

Em **Orders → Detalhes**, **Status na corretora** mostra o estado final confirmado pela Bybit quando registrado. Se a corretora confirmar um cancelamento parcial antes de chegarem os fills, o syfra guarda o recibo e aguarda a confirmação da quantidade executada. Esse recibo continua disponível após reiniciar o executor. Se a ordem desaparecer da API antes de qualquer confirmação, Orders informa **Aguardando confirmação da corretora** e preserva a reserva de margem.

Para uma entrada GTC do Monitor, o syfra guarda o ID numérico devolvido pela BingX e o usa para acompanhar a ordem e cancelar o saldo ao fim do prazo do sinal. Em **Executions → Orders**, uma ordem que aguarda confirmação mantém a reserva de margem. Um cancelamento confirmado com zero executado libera a reserva. Em caso de execução parcial, o executor confere os fills antes de concluir a conciliação.

### Entrada da BingX pendente de conciliação

Se o Monitor publica sinais e o executor suspendeu novas entradas, selecione a conta afetada e confira **Executions → Orders** e **Fills**. Uma recusa explícita da assinatura sem indício de execução encerra a tentativa. Se a resposta do envio for incerta, a reserva é mantida para evitar duplicar a exposição.

Para uma entrada a mercado do Monitor sem ID da corretora ou execução, a verificação automática adicional começa 90 segundos depois de vencer o sinal. Também é possível solicitar a mesma conferência em **Settings → Execution** ou **Executions → Reconciliar entrada**. Confira a conta, o contrato e o horário, informe o token de autorização local e escolha **Consultar BingX e reconciliar**.

O executor só libera a reserva local após duas conferências da mesma conta sem posições, ordens abertas ou registro da tentativa por ID, histórico de ordens e execuções. Ele também verifica se a reserva permaneceu intacta. Uma posição, execução parcial, proteção identificada, divergência ou leitura incompleta impede a liberação. Confira o histórico na corretora se a pendência continuar. A conferência adicional exige histórico dentro dos últimos sete dias e não se aplica a saídas, ordens manuais ou ordens com limite.

A liberação preserva o histórico, não cancela ordens e não reenvia o sinal vencido. Se o Live continuar autorizado, novos sinais podem ser avaliados após a próxima conciliação. O Live desarmado permanece desarmado. Não use **Reset Factory** para tratar uma pendência de execução.

### Funding pendente e alvos cadastrados na BingX

Quando a BingX responde com o código `100410` à consulta de funding em `/openApi/swap/v2/user/income`, o Syfra mostra **Funding pendente** para os contratos afetados. Se as posições, ordens e execuções foram confirmadas, a gestão segue com esses dados. O executor volta a consultar o intervalo pendente automaticamente, inclusive após reiniciar. Os resultados líquidos que dependem do histórico incompleto ficam indisponíveis até a conciliação.

Confira **Executions → Orders → Detalhes** para ver o gatilho e a referência de preço de um stop ou take profit cadastrado na corretora. **Posição inteira** indica que a BingX marcou a ordem para fechar a posição integral. O Syfra mostra a última leitura e preserva a ordem externa. O gatilho pode diferir do preço final de execução.

Se a conta também indicar **STALE**, confira o horário da última leitura, o motivo e a posição com suas proteções diretamente na BingX. Uma falha de leitura de posições, ordens ou execuções exige conciliação própria. Evite redefinir o Factory ou duplicar uma ordem para tentar atualizar o histórico.

## Sinais das estratégias

Abra **3:flow → Signals** ou digite `open signals`. **Sinais detectados** mostra as oportunidades selecionadas pelo Monitor com dados da Bybit. **Avaliações** inclui também os fechamentos em que nenhum lado gerou entrada. Cada linha reúne as variantes com a mesma regra de entrada, contrato e fechamento UTC. As duas abas têm paginação independente.

Expanda a linha para consultar o resultado de Long e Short, os motivos, a fonte da zona, a validade e os recibos. O horário de fechamento identifica a barra. Os horários de avaliação e detecção aparecem quando registrados. O preço de referência é o fechamento Bybit em USDT, quando disponível.

O detalhe acompanha a carteira ou conta da topbar. No paper, confira o fill de abertura ou a recusa de cada variante. Observações antigas podem estar sem fill e sem motivo registrado. O histórico identifica o paper desativado somente quando essa informação foi gravada para a barra.

No live, o detalhe acompanha a publicação do sinal, a decisão da conta, a ordem de entrada e seus fills. Uma simulação é identificada como tal. Mantenha a linha aberta para acompanhar uma ordem pendente até a execução parcial ou completa, com quantidade e horário. A troca de conta preserva a avaliação aberta e consulta o resultado da nova conta. [Desenho inicial da correlação dos recibos](../historico/sinais-e-abertura-de-posicao.md).

**Ordem não enviada** indica que o syfra interrompeu a entrada antes do envio. Por exemplo, um SHORT pode passar na Bybit e o catálogo BingX usado naquela barra pode estar sem um perpétuo USDT-M equivalente. **BingX recusou** identifica uma ordem que o executor vinculou à corretora e conciliou como rejeitada.

Na BingX, o executor consulta a alavancagem configurada no contrato para o lado do sinal e compara com o máximo autorizado pela campanha. Por exemplo, um SHORT configurado em 20× fica bloqueado por uma campanha com teto de 1×, mesmo com saldo suficiente para cobrir todo o valor da posição. Os novos recibos de bloqueio mostram o lado, a alavancagem observada e o teto. Se a leitura do lado estiver indisponível, o recibo identifica essa condição. A política de dimensionamento define o orçamento em USDT.

Para verificar os contratos antes de um sinal, selecione a conta BingX e abra **2:research → Monitor**. O filtro **Com par** mostra as estratégias aprovadas com contrato no catálogo atual daquele ambiente. Em **Setup**, confira o par nativo ou o motivo de exclusão. A cobertura de contrato e a aprovação da estratégia são requisitos separados. A execução de uma entrada também depende da autorização, das condições da conta e da validade do sinal.

## Política publicada pelo Factory

O pedido em `/pesquisa` chega ao Codex. Pela ferramenta MCP `iniciar_pesquisa`, o runtime prepara as variantes com o modelo nativo do AlgoMaker e os indicadores da QuantInsight. O Factory usa o mesmo modelo ao avaliar os contratos e publica os termos da campanha em `factory.json`, no campo `profile.execution_policy`. O terminal exibe esses termos para revisão. Para mudar o nominal no preset atual, inclua na tese, por exemplo, **“Use nominal por entrada de 75 USDT”**. [Operar a pesquisa](operar-pesquisa.md).

| Parâmetro do preset Liquidity Sweep | Origem e aplicação |
| --- | --- |
| Nominal por entrada | O modelo `RiskConfig.fixed_quote` do AlgoMaker usa 250 USDT por padrão. O campo de pesquisa `fixedQuoteUsdt` alimenta o backtest e o dimensionamento nominal padrão. |
| Alavancagem | O preset atual publica um teto de 10×. A pesquisa pode exigir um valor específico dentro desse teto ou autorizar um máximo menor. O executor confere a alavancagem do contrato e do lado na corretora antes de enviar a entrada. A retomada usa as condições gravadas para a conta e a campanha, inclusive nos recibos antigos de 1×. |
| Exposição no modo nominal | O preset reserva uma posição. O teto total e o máximo por ordem coincidem com o nominal. Na autorização, o executor limita ambos à margem disponível observada e grava o resultado. Com nominal de 250 USDT e 80 USDT disponíveis, por exemplo, o teto autorizado é 80 USDT, inclusive em uma campanha com alavancagem máxima de 10×. Depósitos posteriores exigem uma nova autorização para elevar o teto. |
| Preço e cotação | O backtest usa slippage de 2 bps. No preset, a IOC aceita até 2 bps de slippage e a cotação tem validade de 1.000 ms. Na Bybit, o teto padrão de spread é de 4 bps e a diferença máxima frente ao livro de referência é de 2 bps. A pesquisa pode definir o teto de entrada no livro da corretora escolhida. Na BingX, o aviso de spread é emitido acima de 5 bps. |

Para dimensionar por margem na Bybit ou na BingX, inclua esta instrução na pesquisa.

> Divida a margem dedicada ao Monitor entre até 10 posições e aplique a alavancagem de cada contrato.

Com 1.000 USDT autorizados e dez vagas, cada entrada dispõe de até 100 USDT de margem, incluindo a reserva para taxas. A 10×, o nocional fica próximo de 1.000 USDT. A 5×, fica próximo de 500 USDT. O executor verifica a alavancagem do lado da entrada, reserva as taxas e arredonda a quantidade para o lote permitido. Ordens pendentes e posições abertas ocupam a parcela do Monitor até a conciliação. O saldo disponível e os limites da campanha continuam valendo a cada entrada. Para elevar o teto autorizado, revise e autorize a nova política.

O contrato publicado contém versão, origem `algomaker`, ID de campanha, preset, modelo de dimensionamento, universo Bybit e limites. A referência `policyRef` do executor vincula a proposta à conta e ao ambiente. A autorização pelo editor também verifica o recibo do pedido. O executor confere a referência novamente ao admitir entradas. Uma proposta ausente, incompatível ou alterada precisa ser resolvida antes de uma nova autorização. Os dados dos workers necessários para publicá-la e o procedimento para uma campanha já concluída estão no guia de instalação. [Instalação dos workers](operar-pesquisa.md#instalação-e-configuração).

Nas entradas do Monitor pela Bybit, se o livro de profundidade estiver antigo, o executor consulta imediatamente a melhor compra e a melhor venda pelo ticker público do contrato. Usa o horário da resposta da Bybit e a quantidade disponível nesse nível para avaliar a ordem. Se necessário, consulta novamente a profundidade. Enquanto a cotação estiver vencida e o sinal ainda for válido, o recibo pode aguardar outra leitura nos ciclos seguintes. Outros sinais podem ser avaliados nesse intervalo. A política de preço e o tamanho da ordem se aplicam a cada tentativa. [Livro de ofertas](https://bybit-exchange.github.io/docs/v5/market/orderbook) · [Ticker da Bybit](https://bybit-exchange.github.io/docs/v5/market/tickers).

Para autorizar até 20 bps no livro da Bybit, inclua **“Use spread máximo de 20 bps no livro da Bybit para novas entradas do Monitor.”** no novo pedido. Confira o teto em **Settings → Proteções de preço** ao autorizar a campanha. O limite se aplica ao bid/ask das novas entradas e aceita igualdade. O slippage do backtest e a tolerância da ordem têm valores próprios.

O prazo de entrada conta do fechamento do candle. Ao enviar uma ordem do Monitor, o syfra limita a janela de validade da assinatura Bybit ao tempo que resta para a entrada. A corretora processa o pedido de modo assíncrono; o registro de confirmação do fill pode chegar depois do prazo. [Janela de autenticação](https://bybit-exchange.github.io/docs/v5/guide#http-headers-for-authenticated-endpoints) · [Confirmação da ordem](https://bybit-exchange.github.io/docs/v5/order/create-order).

Na execução pela BingX, a Bybit fornece o recibo do sinal e a identidade do contrato. O executor dimensiona e precifica a ordem IOC no livro da BingX. Usa o melhor ask nas compras e o melhor bid nas vendas, aplica o limite de slippage e verifica a profundidade disponível até o preço limite. A diferença entre o preço do sinal Bybit e o preço BingX é informativa. O campo `maxBasisBps` continua no formato da política para compatibilidade.

O syfra registra o spread entre o melhor bid e o melhor ask da BingX nas tentativas automáticas e manuais com cotação válida. Valores acima de 5 bps geram um aviso em **Logs**. Para aplicar um teto às entradas do Monitor, inclua **“Use spread máximo de 6 bps na BingX”** na pesquisa que usará essa conta. O syfra vincula o teto ao recibo da pesquisa e à autorização live. Com esse exemplo, um livro a 6 bps permite seguir com as verificações de entrada e um livro acima de 6 bps gera uma recusa antes do envio. As saídas do Monitor e as ordens manuais seguem suas próprias regras. A opção **“apenas registrar”** mantém o comportamento informativo.

Consulte a medição no detalhe de **Signals**, em **Executions → Activity** para entradas automáticas e nos detalhes da ordem manual em **Executions → Orders**.

Se o livro BingX for anterior ao sinal ou estiver fora da idade permitida, o executor pode repetir a leitura até duas vezes antes de reservar a ordem, com pelo menos um segundo entre tentativas e dentro da validade do recibo. Após a reserva, o executor confere novamente a validade do sinal e da cotação antes do envio.

### Espera por liquidez nas entradas automáticas da BingX

O spread mede a distância entre o melhor bid e o melhor ask. A profundidade mede quanto é possível negociar dentro do limite de preço do cálculo. Um spread de 4 bps pode passar por um teto de 15 bps e ainda faltar volume para a quantidade integral. Nas vendas o executor soma os bids até o piso autorizado. Nas compras soma os asks até o teto. A verificação usa o livro observado e não garante o preço nem o preenchimento de uma ordem Market.

Quando falta apenas profundidade na verificação de uma entrada Market, IOC ou FOK, o recibo fica em **Aguardando liquidez na BingX**. **Signals** mostra a última leitura insuficiente, as quantidades disponível e solicitada, o limite de preço, a contagem de leituras insuficientes e o vencimento exclusivo do recibo. O spread exibido corresponde à última cotação válida. Em **Executions → Activity** acompanhe a espera e o desfecho. A espera não ocupa vaga, não reserva saldo e não envia ordem parcial.

O executor avança o cursor e guarda o recibo no ledger da conta. Cada ciclo concilia a conta e atende saídas, ordens e novos sinais primeiro. Em ciclo livre, reavalia no máximo um recibo, dando preferência ao menos recentemente consultado e respeitando pelo menos um segundo desde a tentativa anterior. A frequência real depende da conciliação e da rede. Se surgir trabalho prioritário durante as leituras, a tentativa pode ceder a vez antes da reserva. Uma fila ocupada pode deixar um sinal vencer. Não há espera ativa por liquidez.

Cada reavaliação confere novamente a autorização, o contrato, o lado, o saldo, as vagas, o risco, a alavancagem, o tamanho e o livro. Preserva a variante e o relógio originais. Para uma janela inclusiva de 120 s, o último instante admissível é o fechamento mais 120.000 ms, limitado pela validade do recibo. Uma cotação desatualizada na reavaliação cede a vez a outro ciclo. Um veto de spread, margem ou risco continua bloqueando a entrada. Monitor pausado, autorização revogada ou troca de campanha encerram a espera quando detectados. Um reinício com a mesma autorização permite retomar o recibo ainda válido. Depois de reservar a ordem, respostas incertas e fills parciais seguem a conciliação habitual.

Essa fila atende ao executor Live. A simulação de observação, as ordens manuais, o Chase, as entradas passivas, o Paper, o Factory e o replay histórico de livro único mantêm suas regras. Um resultado histórico de profundidade insuficiente continua encerrado.

Para reproduzir em diretórios temporários, execute `python3 -B -m unittest execution.tests.test_quote_retries diagnostics.test_collect`. O cenário V6-A usa duas variantes, short a mercado, 100 USDT divididos em 20 vagas, alavancagem por lado, 2 bps de deslizamento, teto de 15 bps e prazo de 120 s. Acompanhe a idade dos sinais novos, o atendimento das saídas, a quantidade de esperas, as admissões e os vencimentos por conta. Para reverter, pause novas admissões pelo controle da campanha, confirme que as esperas foram encerradas, preserve a gestão das posições e planeje a troca coordenada de versão do executor e da interface. Mantenha o ledger, as ordens e as proteções. O esquema é aditivo.

## Cobertura Bybit → BingX

Em **Settings → Execution → Live · BingX**, você pode consultar a cobertura de **Mainnet** e **VST** antes de conectar uma conta. O painel mostra quantas moedas base aparecem nas duas corretoras, quantos contratos passaram pela validação e o motivo das exclusões. Pesquise pelo símbolo de origem (por exemplo, `LINKUSDT`) ou de execução (`LINK-USDT`). A origem dos sinais é sempre a Bybit mainnet. O universo de pesquisa do Factory independe da cobertura BingX.

O syfra consulta os catálogos públicos a cada hora e salva uma cópia por ambiente em `$SYFRA_EXECUTION_DIR/catalog/`. O worker live e o timer público compartilham o mesmo cache e prazo de atualização. Se uma consulta falhar, a próxima tentativa fica agendada para um minuto depois. Com duas horas desde a última atualização válida, o executor suspende novas entradas BingX até obter um catálogo válido. As posições já abertas continuam sob gestão pelo contrato registrado na entrada, inclusive se o par sair da seleção.

O timer de usuário mantém a cobertura atualizada enquanto você usa o Factory ou o Paper, inclusive com o terminal fechado e o worker live parado. Ele verifica a cada minuto se uma consulta está pendente. Para habilitá-lo em um checkout instalado em `~/Projects/SPECTRALNULL/syfra`, execute na raiz do projeto. Em outro caminho ou com um diretório de dados personalizado, ajuste `WorkingDirectory` e `Environment=SYFRA_EXECUTION_DIR=...` na unidade de serviço.

```sh
systemctl --user link "$PWD/execution/systemd/syfra-bingx-catalog.service" "$PWD/execution/systemd/syfra-bingx-catalog.timer"
systemctl --user enable --now syfra-bingx-catalog.timer
systemctl --user list-timers syfra-bingx-catalog.timer
```

**Refresh listings** permite atualizar manualmente. Para desligar o agendamento independente, use `systemctl --user disable --now syfra-bingx-catalog.timer`.

Para admitir um par, o syfra exige perpétuos cripto em USDT com a mesma unidade de ativo, listagens vigentes, regras de negociação válidas e abertura e fechamento habilitados na API BingX. Pares com multiplicador ou equivalência incerta aparecem entre as exclusões. Antes de uma entrada, o executor confere novamente a identidade dos instrumentos e os limites da conta. [Instrumentos Bybit V5](https://bybit-exchange.github.io/docs/v5/market/instrument) · [Contratos USDT-M BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-market/api-reference.md).

Uma nova autorização BingX inclui futuros pares elegíveis da mesma campanha, dentro do teto da conta. Um contrato que sair da interseção perde a elegibilidade para novas entradas. Assinaturas de versões anteriores conservam seus termos originais até serem encerradas.

Para atualizar ou inspecionar o catálogo pelo terminal, execute na raiz do syfra. Ambos os comandos usam apenas dados públicos.

```sh
python3 -B -m execution.catalog --state-dir "${SYFRA_EXECUTION_DIR:-../zustmme/.state/live}" --environment mainnet refresh
python3 -B -m execution.catalog --state-dir "${SYFRA_EXECUTION_DIR:-../zustmme/.state/live}" --environment vst status
```

O replay offline usa a correspondência e a vigência gravadas para o período do ensaio. Uma listagem descoberta hoje só participa de um replay histórico quando há registro da equivalência naquele período.

## Runtime paper e publicador

O indicador **LIVE ×N** ao lado da engrenagem conta as contas armadas ou com saídas em gestão, inclusive quando a barra superior exibe uma carteira paper. Clique na engrenagem para ver os ambientes dessas contas e acessar seus controles.

O Monitor do repositório irmão `zustmme` usa o ledger original em `monitor/paper.sqlite3`, os ledgers nomeados em `monitor/wallets/` e a fila de sinais em `monitor/signals.sqlite3`. Você pode selecionar outra carteira com posições abertas. A carteira selecionada recebe novas entradas. Nas demais, o Monitor continua marcando as posições, processando as saídas agendadas e conciliando o funding, inclusive após o encerramento da posição. Ao retomar uma carteira, confira os fills e o patrimônio acumulados nesse período. A próxima entrada exige um fechamento posterior à seleção.

O Monitor usa um único feed de candles Bybit em todas as carteiras. Ele conclui cada ciclo antes de aplicar uma troca. Se a interface informar que o ciclo está em andamento, repita o comando ao final do ciclo. Para usar a troca com posições abertas, o processo do Monitor deve estar na versão atualizada.

A [integração original das carteiras Paper](../historico/integracao-workers.md#carteiras-paper-e-publicador) documenta os patches usados em versões anteriores. O Monitor publica o recibo original e a elegibilidade antes da admissão pela carteira paper. O consumo pelo executor live tem cursor próprio por conta e continua durante a pausa das entradas paper. **Iniciar Factory + Paper** conserva seu papel no supervisor. A fila precisa do Monitor em execução e de um heartbeat recente.

## Host de execução live

Use um host Linux de usuário único para os serviços locais. O serviço pode funcionar com a aba e o servidor Vite fechados. Nos exemplos, os comandos partem da raiz do syfra e as variáveis contêm caminhos absolutos.

```sh
export SYFRA_STRATEGY_STATE_DIR="$(realpath ../zustmme/.state)"
export SYFRA_EXECUTION_DIR="$SYFRA_STRATEGY_STATE_DIR/live"
install -d -m 700 "$SYFRA_EXECUTION_DIR"
python3 -m venv "$SYFRA_EXECUTION_DIR/venv"
"$SYFRA_EXECUTION_DIR/venv/bin/pip" install -r execution/requirements.txt
export SYFRA_EXECUTION_PYTHON="$SYFRA_EXECUTION_DIR/venv/bin/python"
```

### Conectar a Bybit Mainnet

No navegador local, abra **Settings → Execution → Live · Bybit**. Preencha **API key** e **API secret** com a chave HMAC da conta Unified e clique em **Verificar e conectar**. O executor consulta a identidade, as permissões, a carteira USDT, as posições e as ordens abertas. A conta entra em observação após a verificação. Confira a referência da conta, a data da última leitura, os saldos e a permissão para enviar ordens de derivativos. Uma chave de leitura permite observar a conta se as consultas privadas forem autorizadas.

O cadastro usa o host Linux do syfra. As referências da conta ficam em `$SYFRA_EXECUTION_DIR/accounts.json` e os segredos no arquivo privado `syfra/execution.env` descrito abaixo. Para trocar as chaves da mesma conta, use **Atualizar credenciais da Bybit Mainnet** em observação. Para consultar novamente com as chaves gravadas, use **Refresh account preflight**.

Cada conta live tem seu próprio Factory, Monitor, seleção de campanha e fila de sinais. A conta selecionada na topbar define a mesa de pesquisa, os comandos de Actions e os sinais exibidos em Flow. Pausar, restaurar ou resetar a campanha da Bybit mantém a campanha da BingX em execução e vice-versa. O executor verifica o vínculo entre o recibo de pesquisa, a campanha e a conta antes da admissão live.

Informe na pesquisa a quantidade de CPUs do Factory daquela conta. Se outra conta tiver uma campanha ativa, o syfra mostra a conta e o número de núcleos configurado e permite revisar o pedido ou confirmar o envio. Por exemplo, em um host com quatro núcleos disponíveis, pode-se solicitar dois por conta ou um para a Bybit e três para a BingX. O operador escolhe a divisão. Cada Factory continua sujeito ao limite individual aceito pelo motor.

Na atualização de uma instalação existente, a campanha já vinculada conserva o diretório e os serviços originais. Novas campanhas das outras contas usam diretórios sob `account-runtimes/` na área de estado. O serviço `syfra-execution` precisa carregar a versão com suporte a filas por conta para autorizar a execução live nesses diretórios. Faça essa atualização em uma janela de manutenção compatível com a exposição aberta.

### Transferir um cadastro Bybit ao executor dedicado

Instale a unidade dedicada a partir do checkout. O arquivo distribuído usa `%h/Projects/SPECTRALNULL/syfra` e lê `~/.config/syfra/execution.env`. Se sua instalação usa outros caminhos, ajuste a unidade para o mesmo checkout, ambiente e diretórios de estado da instalação existente.

```sh
systemctl --user link "$PWD/execution/systemd/syfra-execution-bybit.service"
systemctl --user daemon-reload
```

Escolha o ID Bybit exibido em Settings e o diretório live utilizado pelo serviço. A Bybit deve estar em observação, com conciliação recente, sem ordens pendentes ou posições abertas. Para um diretório de campanhas personalizado, passe também `--strategy-state-dir` com o mesmo valor usado pela unidade.

```sh
python3 -B -m execution.bybit_registry --state-dir "$SYFRA_EXECUTION_DIR" --account bybit-mainnet
```

O comando aguarda o ciclo em andamento dessa conta no executor compartilhado e publica o registro em `accounts-bybit.json`. A conta conserva o ID, a distribuição de saldo e o histórico. Se o processo for interrompido, repita o mesmo comando para concluir a transferência. O cadastro BingX fica em `accounts.json` e a unidade compartilhada segue atendendo a BingX. Após a transferência, Actions pode iniciar o executor dedicado para a conta Bybit.

### Cadastro pelo host

Em uma instalação nova, `execution/accounts.example.json` serve de referência para **Bybit testnet** e **BingX VST**. Acrescente os registros desejados ao cadastro existente, com IDs distintos e ambiente explícito. Cada registro define o alias e os nomes das variáveis que contêm a chave e o segredo.

Em `~/.config/syfra/execution.env`, defina uma atribuição por linha com os nomes do cadastro, por exemplo `SYFRA_BINGX_KEY=...` e `SYFRA_BINGX_SECRET=...`. O arquivo deve pertencer ao usuário do syfra e ter permissão `600`. Se você usa `XDG_CONFIG_HOME`, o syfra procura `syfra/execution.env` nesse diretório. **Connect and check account** e o worker leem o arquivo ao construir o adaptador. Os valores são literais, com suporte a aspas e ao prefixo `export`. Um par completo definido no ambiente do processo tem precedência. Se apenas uma das referências estiver no ambiente, configure ambas na mesma origem e repita a verificação.

Quando a BingX informa que o IP diverge da lista autorizada (`100419`), edite a restrição de IP da chave na corretora, adicione o IP público de saída do host do syfra e repita **Connect and check account**. A sessão **Bybit wallet reader (read-only)** na engrenagem continua disponível para consultas avulsas.

Para autorizar campanhas live e alterações na distribuição do saldo pela interface, configure `SYFRA_EXECUTION_CONTROL_TOKEN` no servidor ou crie um token local exclusivo. O comando abaixo cria um arquivo com permissões de proprietário e falha se o arquivo já existir.

```sh
python3 -c 'import os,secrets,pathlib; p=pathlib.Path(os.environ["SYFRA_EXECUTION_DIR"])/"control.token"; fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600); os.write(fd,secrets.token_hex(32).encode()); os.close(fd)'
```

O operador usa o conteúdo desse arquivo em **Local authorization token** ao armar ou desarmar. O token é separado da chave da corretora. As respostas da ponte trazem o alias e uma identificação parcial da conta.

Em primeiro plano, inicie o consumidor com `./execution/run-worker.sh`. Para supervisão via systemd de usuário, configure um arquivo de ambiente privado com as variáveis acima e as referências de credenciais. Um exemplo de unidade para uma instalação em `%h/Projects/SPECTRALNULL/syfra` segue abaixo. Ajuste o caminho ao seu checkout, salve em `~/.config/systemd/user/syfra-execution.service` e carregue com `systemctl --user daemon-reload` e `systemctl --user enable --now syfra-execution`. A instalação nova começa em observação. Uma instalação existente recupera sua intenção gravada e concilia antes de novas entradas.

```ini
[Unit]
Description=syfra live execution
After=network-online.target

[Service]
ExecStart=%h/Projects/SPECTRALNULL/syfra/execution/run-worker.sh
EnvironmentFile=%h/.config/syfra/execution.env
UMask=0077
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

## Ordens e verificação

### Separar saldo manual e saldo das campanhas

Em **Settings → Execution**, selecione a conta live Bybit ou BingX e conecte-a. Em **Distribuição do saldo · USDT**, informe as duas parcelas, confirme com o token local e salve. A divisão pertence à identidade da conta e ao ambiente. Cada parcela pode ser zero e você pode deixar parte do saldo sem alocação. Os valores são limites de uso dentro do syfra. O dinheiro permanece na conta da corretora.

Para iniciar ou retomar uma campanha live, a conta precisa de uma divisão salva e de saldo atribuído ao Monitor. O teto da campanha, o número de vagas e o limite por posição da política autorizada se aplicam dentro dessa parcela. Para abrir um trade por iniciativa própria, use a parcela manual. As reservas de ordens e as posições confirmadas ocupam saldo da respectiva origem. Uma alteração de distribuição deve cobrir a exposição já assumida. Contas existentes começam sem valores presumidos. A criação e a retomada de carteiras paper seguem o fluxo habitual.

### Operar pela janela Manual trading

Abra **3:flow → Manual trading** ou digite `open manual`. Selecione o contrato e o lado. **Margem máxima** é o orçamento da parcela Manual em USDT. **Preço limite** é o preço por unidade da moeda base. Uma compra limita o preço máximo e uma venda, o mínimo. Para revisar, o syfra lê o livro e a alavancagem da conta para aquele contrato e lado. A revisão mostra a quantidade estimada, a exposição nominal e a reserva com taxas. Confira os valores e clique em **Confirmar envio da GTC** ou **Confirmar envio da IOC**. Na mainnet, esse clique autoriza uma ordem real. A confirmação manual usa a conexão direta do navegador local e verifica se ela pertence ao mesmo usuário Linux que iniciou o syfra.

Com 10 USDT de margem, alavancagem de 10× e BTC a 58.350 USDT, o teto teórico de exposição é 100 USDT antes de taxas e arredondamento. O executor provisiona taxas de entrada e saída e arredonda a quantidade para baixo conforme o lote. Ao enviar, verifica novamente a margem, a alavancagem, os preços e as regras do contrato. Uma mudança de alavancagem antes do envio exige nova revisão. Após o envio, o saldo comprometido acompanha os fills e a margem exigida pela corretora. A abertura manual também funciona com a campanha desarmada quando a conta está conectada, conciliada e autorizada a negociar.

**GTC** é a validade padrão. A quantidade pendente fica no livro da corretora até executar ou ser cancelada. A reserva manual acompanha a ordem inclusive após reabrir o terminal. Abra **Executions → Orders** para acompanhar a solicitação desde a fila, consultar a quantidade executada e cancelar o saldo pendente. O comando `open orders` abre essa aba diretamente. A opção **IOC** executa a quantidade disponível de imediato dentro do limite e cancela o restante. O histórico identifica a validade de cada entrada. Tickets antigos conservam o valor nominal e a validade originalmente confirmados.

### Entradas do Monitor na Bybit

Em **Settings**, selecione **Live · Bybit** e a conta que vai executar a campanha. Na revisão da política, escolha **Modo de entrada do Monitor → A mercado** e confirme a autorização. O padrão é **Limite IOC**. Se a campanha já estiver autorizada, use **Disarm entries · keep managing exits** e aguarde a conta voltar à observação para revisar o modo. Em uma nova pesquisa, você também pode pedir **“Use entradas a mercado no Monitor da Bybit”** e confirmar o modo na revisão.

O executor envia uma ordem `Market` à Bybit com quantidade em moeda base. Ele dimensiona a ordem com o saldo reservado ao Monitor, verifica o livro e o prazo do sinal e envia a tolerância de slippage compatível com a política. A Bybit aplica essa tolerância sobre a melhor oferta no momento em que recebe a ordem. Dependendo da liquidez, a entrada pode executar parcialmente ou encerrar sem fill. O Monitor gerencia a saída da quantidade efetivamente executada. **Executions → Orders** identifica o tipo enviado. [Ordens a mercado na API V5 da Bybit](https://bybit-exchange.github.io/docs/v5/order/create-order)

### Stop Loss e Take Profit personalizados no Monitor BingX

Para uma campanha sem modo de entrada explícito, a revisão de execução em **/pesquisa** oferece **Market Order** no seletor **Modo de entrada do Monitor** quando o executor anuncia suporte. **Iniciar live na BingX** exige heartbeat atual e a confirmação da política selecionada.

Para configurar antes da primeira ordem, mantenha a conta BingX em observação e aguarde o Factory publicar a campanha e o executor da conta ficar pronto. Selecione a conta na barra superior e abra **2:research → Actions**. Clique em **Pausar Monitor → Alterar entrada e saída** e marque **Personalizar Stop Loss e Take Profit**. Escolha os parâmetros, clique em **Salvar métodos** e em **Retomar Monitor**. Confira os métodos na revisão e autorize a execução live da campanha.

| Controle | Opções |
| --- | --- |
| Entrada e execução do Take Profit | Market Order, Limite GTC, IOC, Chase único com expiração ou Chase contínuo com limite de reajustes e expiração. |
| Stop Loss | Extremo do candle de sweep, múltiplo de ATR14, perda percentual de ROI ou distância derivada de risco/retorno. Em risco/retorno, a distância até o alvo indicada em ATR ou ROI é dividida pelo múltiplo. |
| Take Profit | Múltiplo do risco até o stop, múltiplo de ATR14 ou ganho percentual de ROI. Quando o stop usa risco/retorno, o alvo precisa usar ATR ou ROI. |

Para configurar **stop em −25% de ROI** e **alvo em +50% de ROI**, selecione ROI nos dois controles e informe **25** no Stop Loss e **50** no Take Profit. O ROI é bruto sobre a margem inicial, com a alavancagem verificada na entrada. O cálculo usa a direção do preço e exclui taxas e funding. O ATR14 usa candles LAST fechados de 15 minutos da Bybit até o fechamento do sinal.

O stop nativo a mercado segue anexado à entrada. Quando depende do preço, ele é fixado com a cotação de referência da ordem a mercado ou o preço da ordem limite inicial. Um reajuste do Chase conserva o mesmo stop. O Take Profit usa a média dos fills de entrada conciliados. A diferença entre referência e fill, o arredondamento ao tick e o preço efetivo de saída podem alterar o ROI realizado. Uma tentativa de realização por Chase que expire conserva o stop nativo da posição. [Ordens condicionais USDT-M da BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md).

Esses ajustes substituem a saída original nas novas entradas live dessa campanha. As posições abertas continuam com os métodos gravados na entrada. As métricas do Factory continuam refletindo o perfil de backtest original. Configure ATR, ROI e múltiplos live personalizados por **Actions**, com o executor que anuncia suporte à proteção personalizada.

### Sweep 3R do Monitor na BingX

Em `/pesquisa`, selecione a conta **Live · BingX** e inclua na tese:

> Use entrada a mercado na BingX. Anexe um stop a mercado no extremo do candle de sweep da Bybit. Fixe o alvo em 3R a partir do preço médio executado na BingX. Use saída GTC com Chase contínuo somente no take profit.

Confira o destino, a entrada e a saída no recibo antes de autorizar. A entrada protegida aceita limite IOC ou Market. Em Market, o executor valida o livro disponível, o spread autorizado e o prazo do sinal antes do envio. O preço final depende dos fills da BingX. A ordem de entrada já leva o `STOP_MARKET` com gatilho pelo último preço negociado na BingX. [Ordens USDT-M e stop anexado na API BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md)

O stop usa a mínima do candle Bybit para o long e a máxima para o short. O executor exige que esse preço seja válido no tick da BingX. Com a entrada conciliada, a distância entre o preço médio executado e o stop define 1R. O take profit é uma limite GTC `reduce-only`, arredondada para um tick que preserve pelo menos 3R. Por exemplo, uma compra executada em média a 100 com stop a 98 tem alvo a 106.

O alvo já fica no livro. Com o Chase autorizado, um toque no alvo ou um fill ativa o acompanhamento da quantidade restante. A venda acompanha o ask com piso em 3R, e a compra acompanha o bid com teto em 3R. Uma limite que já pode executar conserva sua prioridade. Cada reposição aguarda confirmação do cancelamento e dos fills da ordem anterior. O stop fica ativo durante o Chase. A GTC pode continuar pendente após um toque sem liquidez suficiente.

Após o fechamento total, o executor cancela a proteção restante que conseguiu vincular à entrada. Se a BingX omitir o vínculo de uma ordem e ainda houver uma proteção compatível no livro, o syfra preserva a ordem e aguarda a conciliação daquele contrato antes de admitir outra entrada nele.

### Chase Order

#### Entradas do Monitor na BingX com GTC passiva

Para uma campanha BingX já aceita com IOC, abra **Settings → Controle da execução → Disarm entries · keep managing exits**. Quando a conta voltar para observação, escolha **Modo de entrada do Monitor → GTC passiva + Chase** e confirme a autorização. A mesma pesquisa e seus resultados continuam selecionados. Entradas já encerradas mantêm seus recibos. Para voltar à IOC, suspenda e reautorize a campanha com **Limite IOC**.

Nos novos sinais, o executor coloca a compra 0,20% abaixo do melhor bid ou a venda 0,20% acima do melhor ask da BingX, com arredondamento para o tick do contrato. Depois acompanha o bid para compras e o ask para vendas, respeitando o slippage autorizado, o spread e o saldo do Monitor. A primeira atualização pode ocorrer a partir de 1,05 segundo. Uma reposição exige confirmação do cancelamento da ordem anterior e de quantidade executada igual a zero. Se houver fill parcial, o executor cancela o restante e gerencia a saída da quantidade executada pela estratégia.

GTC define a validade da ordem. O executor calcula o limite com o livro observado. Se o livro mudar durante o envio, pode ocorrer execução como taker dentro desse limite.

O prazo conta desde o fechamento do candle. Nos 2,5 segundos finais, o executor encerra as reposições e solicita o cancelamento do saldo pendente. Uma ordem GTC pode continuar no livro durante uma falha do executor ou da conexão. Ao retomar, o executor consulta a ordem e os fills e verifica os cancelamentos pendentes. Em **3:flow → Signals**, o recibo identifica a validade, as tentativas de reposição e a quantidade executada. Um fill registrado pela BingX após o prazo aparece também em **Logs**.

#### Ordens manuais na Bybit e na BingX

Uma ordem limite GTC mantém o preço enviado. Uma compra pode executar no limite ou abaixo dele. Uma venda pode executar no limite ou acima dele. O fill fica vinculado ao ID da ordem que executou.

Em **Executions → Orders**, clique em **Revisar Chase** na linha de uma entrada ou saída limite GTC enviada manualmente pelo syfra e ainda aberta na corretora selecionada. A revisão exibe a conta, o preço atual, a melhor compra ou venda e a quantidade pendente. Escolha o modo e clique em **Confirmar Chase**.

- **Reposicionar uma vez** troca o preço da ordem uma vez. O preço revisado funciona como teto de compra ou piso de venda.
- **Acompanhar continuamente** acompanha o melhor bid para compras ou o melhor ask para vendas. Informe o máximo que aceita pagar ou o mínimo que aceita receber. O executor local mantém esse acompanhamento inclusive depois que você fecha a janela.

Na **Bybit**, o executor altera o preço da ordem original pelo ID da corretora. A quantidade e os fills continuam vinculados ao mesmo ticket. Uma saída mantém a instrução `reduceOnly`. Durante a confirmação, a coluna **Status** indica **Aguardando reajuste da Bybit**. O preço registrado é atualizado quando o executor confirma o preço na corretora. [Alteração de ordens na API V5 da Bybit](https://bybit-exchange.github.io/docs/v5/order/amend-order)

Se o novo preço exigir mais margem do que você autorizou para a entrada, o executor mantém a ordem no último preço confirmado. Se a resposta a um reajuste ficar incerta, ele suspende o acompanhamento e continua consultando a ordem. O motivo aparece em **Detalhes** e você pode cancelar a quantidade pendente.

Na **BingX**, o syfra aguarda a confirmação do cancelamento e concilia os fills antes de colocar a quantidade restante. Em **Detalhes**, os tickets inicial e anterior permitem acompanhar as substituições. Uma operação feita no app da corretora pode aparecer como a ordem original cancelada e uma execução com outro ID.

**Parar Chase** encerra o acompanhamento e mantém a GTC. Um reajuste já enviado pode terminar. **Cancelar saldo pendente** encerra o acompanhamento e solicita o cancelamento da quantidade em aberto. Com o executor local offline, a última GTC pode continuar no livro da corretora.

### Fechar uma posição live

Em **Positions → OPEN**, selecione a linha e abra **Fechar posição** no detalhe. A quantidade inicial corresponde à posição inteira. Para uma redução parcial, informe a quantidade em moeda base. Escolha **Mercado** ou **Limite · GTC**. Na segunda opção, informe o preço em USDT por unidade. Confira a conta, o lado e a quantidade na revisão e clique no botão de confirmação do fechamento.

Se você encerrar a posição pelo aplicativo da BingX, o executor compara os fills da corretora com a posição registrada no syfra. Para reconhecer o fechamento integral, ele exige uma única posição identificável naquele contrato, o contrato zerado em modo one-way, ausência de ordens pendentes no contrato e fills de saída que expliquem exatamente a quantidade restante. O trade passa para **Positions → CLOSED** com sua origem de abertura. Os fills enviados pelo aplicativo da BingX aparecem como **Exchange** em **Executions → Fills**. Um fechamento parcial ou ambíguo mantém a pendência de conciliação.

O fechamento compra para reduzir um short e vende para reduzir um long. O executor verifica novamente a posição e a quantidade e envia a ordem com `reduce-only`. A ação depende de uma posição conciliada e identificável na conta selecionada. Se um saldo de entrada ainda está aberto no mesmo contrato, cancele-o antes de fechar a posição. Acompanhe o pedido em **Executions → Orders**. Os fills conciliados aparecem em **Executions → Fills** e atualizam a animação de **Positions**. O syfra habilita os novos comandos quando o executor em execução anuncia suporte a eles. [Ordens USDT-M da BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md) · [Ordens Bybit V5](https://bybit-exchange.github.io/docs/v5/order/create-order).

Na Bybit, o executor usa o horário de abertura publicado em `openTime` para reconhecer a posição durante fills parciais. Quando a corretora fornece apenas a sequência `seq`, uma mudança de sequência exige nova confirmação. Nesse caso, o syfra solicita o cancelamento do saldo de um fechamento limitado que ainda esteja no livro. Na BingX, a comparação usa o identificador de posição da corretora. [Identidade e sequência da posição na Bybit](https://bybit-exchange.github.io/docs/v5/position).

O executor BingX confere o relógio e a identidade da conta. Em seguida, lê saldo, posições e ordens abertas em paralelo com a verificação das permissões, do modo de posição, da comissão e da alavancagem. Cada grupo reutiliza sua conexão HTTPS e ambos precisam concluir a leitura. Saldo e comissão usam apenas timestamp e assinatura na consulta. Diante de uma falha transitória de leitura, o adaptador pode tentar uma segunda vez com nova assinatura. Quando a API identifica uma incompatibilidade de horário, ele mede o desvio novamente. Envios e cancelamentos seguem com tentativa única. Uma falha na conciliação mantém o sinal na fila, sujeito ao prazo original de entrada. [Autenticação BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/references/authentication.md) · [Consultas de conta BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-account/api-reference.md).

Para acompanhar sinais com uma chave de leitura, conecte a conta, revise a política da campanha e clique em **Observe signals**. A aba **3:flow → Executions → Activity** registra cada admissão hipotética com quantidade, preço limite e atraso desde a decisão Bybit, ou o motivo da recusa. O saldo vem da corretora. Para permitir ordens reais, confirme a política e a conta e informe o token local na autorização. O executor considera os sinais a partir dessa nova inscrição.

A autorização vale para a conta, ambiente, seleção de contratos e campanha. O primeiro fechamento precisa ser posterior à inscrição. O executor calcula a variante vencedora pelo PF líquido com a razão exata entre ganhos e perdas e usa o ID para desempate. Antes do envio, reconfere validade do sinal, modo de posição, saldo, autorização, preços e liquidez. O padrão de entrada é limite IOC. A pesquisa pode autorizar entrada a mercado na Bybit ou na BingX. Campanhas BingX com saída por tempo também podem autorizar entrada GTC passiva com Chase. As saídas de 8 ou 16 barras usam o fechamento Bybit original como referência temporal e enviam reduções na conta de execução.

O worker persiste a intenção e o ID de cliente antes de enviar. Um ACK ainda aguarda os fills. Um envio de resultado incerto conserva a reserva e suspende novas entradas até conciliar. Em **3:flow**, **Positions** mostra as posições, **Executions → Orders** mostra o estado das ordens da conta e **Executions → Fills** apresenta os fills. O executor trabalha em modo one-way e verifica a origem das ordens e posições por conta e contrato. Os testes automatizados usam transporte simulado. Ao armar uma conta, o worker usa o ambiente da corretora registrado para aquele ID. O percurso com VST/testnet e o extrato da conta do operador dependem das respectivas credenciais e da autorização no ambiente escolhido. [Ordens Bybit V5](https://bybit-exchange.github.io/docs/v5/order/create-order) · [Ordens USDT-M BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md).

```sh
npm test
npm run build
python3 -B -m unittest discover -s execution/tests
```

O guia do feed contém o comando para executar os testes Python do Monitor com as dependências do AlgoMaker e da QuantInsight. [Validação do runtime](../arquitetura/strategy-feed.md#validação-local)

Na Bybit Unified, o executor consulta o modo de margem da conta. Em margem isolada, o disponível em USDT parte do saldo da carteira e desconta as margens de posições e ordens, o saldo bloqueado e os bônus. Em margem cruzada, o executor converte o disponível global de USD para USDT e aplica o limite livre da própria moeda. Margem de portfólio e contratos cuja alavancagem a corretora não informa impedem a aprovação da conta para novas entradas. [Saldo da carteira Bybit V5](https://bybit-exchange.github.io/docs/v5/account/wallet-balance) · [Modo de margem da conta](https://bybit-exchange.github.io/docs/v5/account/account-info)

### Validar os parâmetros de ordem na BingX VST

Para verificar a chave e o formato de uma entrada IOC com o endpoint de diagnóstico da corretora, selecione o ID da conta VST do cadastro local. Preencha a quantidade em moeda base e o preço limite em USDT conforme o contrato e a cotação do ensaio. O utilitário consulta os catálogos e envia os parâmetros exclusivamente para `POST /openApi/swap/v2/trade/order/test` no VST. Esse endpoint simula a validação da ordem. O resultado não gera fill, posição nem autorização da estratégia. [Rota oficial de teste da BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md)

```sh
"$SYFRA_EXECUTION_PYTHON" -B -m execution.vst_check --accounts "$SYFRA_EXECUTION_DIR/accounts.json" --account bingx-vst --symbol BTCUSDT --side buy --qty 0.001 --price 100000
```

Se houver um identificador de origem emitido pela BingX para sua integração, indique o nome de sua variável de ambiente em `source_key_ref` no cadastro da conta. O adaptador o envia em `X-SOURCE-KEY` somente ao host BingX selecionado.

A BingX disponibiliza sete dias de histórico na rota `fillHistory`. Em cada ciclo o executor prioriza as ordens e posições abertas. Para contratos já zerados, recupera o histórico em rodízio, um contrato e até 24 horas por ciclo. Uma falha na recuperação de um contrato zerado aparece no portfólio e impede reabrir aquele contrato enquanto houver uma lacuna. Se a lacuna passar da retenção de sete dias, confira o extrato da conta para a conciliação manual. O histórico já registrado no ledger local continua disponível. [Histórico de fills da BingX](https://bingx-api.github.io/docs-v3/)

## Replay offline com profundidade da BingX

Os arquivos de observação desse replay registram o livro e as regras dos contratos. Campanhas com margem por vaga exigem também a alavancagem histórica de cada lado, um dado ausente desse formato. Use o replay offline para campanhas com dimensionamento nominal.

Use o replay para medir como decisões Bybit teriam sido executadas nos preços registrados da BingX. Ele lê um arquivo JSONL com um envelope original por linha, ou uma cópia consistente de `monitor/signals.sqlite3`. Forneça os livros da BingX, as regras vigentes e a cobertura do histórico de funding. A execução simulada usa o primeiro livro BingX observado depois da latência configurada. O fechamento Bybit registrado no recibo serve para calcular o desvio apresentado no relatório. O resultado vai para a saída padrão.

O campo `sourceListing` identifica a listagem Bybit por `[symbolId, launchTime]`. O primeiro elemento pode ser `null` quando o catálogo o omite. O segundo é o lançamento em milissegundos UTC. O replay e o executor comparam ambos com a identidade registrada no recibo antes de admitir o contrato.

```sh
python3 -B -m execution.replay --signals recibos.jsonl --observations mercado.jsonl --config ensaio.json
```

Em `ensaio.json`, informe o ID real da campanha, marco de inscrição em UTC, capital simulado, latência em milissegundos, atraso máximo admitido para a saída, taxa taker decimal e os valores da política do período. O exemplo restringe o ensaio offline a BTCUSDT usando o nominal padrão. Para reproduzir uma campanha, use a versão de listagem e os limites efetivamente registrados.

```json
{
  "campaignId": "campanha-exemplo", "subscribedAfterMs": 1795800000000,
  "initialCapitalUsdt": "1000", "latencyMs": 100, "maxExitWaitMs": 5000, "takerFeeRate": "0.0005",
  "policy": {
    "budgetUsdt": "250", "orderCapUsdt": "250", "maxPositions": 1, "maxLeverage": "10",
    "maxSpreadBps": "4", "maxBasisBps": "2", "maxSlippageBps": "2", "maxQuoteAgeMs": 1000,
    "symbols": ["BTCUSDT"]
  },
  "instruments": {"BTCUSDT": {
    "symbol": "BTC-USDT", "version": "btc-exemplo", "sourceListing": [null, 1585526400000],
    "validFromMs": 1795800000000, "validUntilMs": 1796000000000,
    "canOpen": true, "canClose": true, "tick": "0.1", "step": "0.0001", "minQty": "0.0001",
    "minNotional": "5", "maxQty": null
  }},
  "fundingCoverage": {"BTC-USDT": [1795800000000, 1796000000000]}
}
```

Para simular o teto de entrada de uma pesquisa BingX, acrescente `"bingxEntrySpreadCapBps": "6"` em `policy`.

Cada linha de `mercado.jsonl` traz o horário de evento UTC e, para livros, o instante de recebimento. Níveis usam pares de preço e quantidade em unidade base. Um `mark` opcional na amostra BingX permite marcar o patrimônio pelo preço publicado. Sem esse campo, o ensaio usa o ponto médio do book e identifica o drawdown como amostrado. Para `funding`, informe a taxa decimal liquidada e o preço de marcação da liquidação. Declare em `fundingCoverage` apenas intervalos nos quais todas as liquidações foram coletadas.

```jsonl
{"kind":"book","venue":"bingx","symbol":"BTC-USDT","time":1795867206700,"receivedAt":1795867206750,"bids":[["99999","1"]],"asks":[["100002","0.7"]],"mark":"100000"}
{"kind":"funding","venue":"bingx","symbol":"BTC-USDT","time":1795881600000,"rate":"0.0001","mark":"100050"}
```

O relatório associa cada recibo a uma entrada ou a um motivo de recusa. Nas entradas mostra a variante, o atraso desde a decisão, o desvio em bps frente ao fechamento Bybit, o spread e o impacto frente ao melhor nível do book. A quantidade respeita orçamento, profundidade, tick, passo e mínimos da BingX. O preço é uma estimativa por VWAP da profundidade observada depois da latência. O modelo usa caixa sem alavancagem adicional e taxa taker fixa. Fila de ordens, profundidade não observada, liquidação forçada e fills privados estão fora dessa estimativa.

A saída usa o primeiro book com profundidade suficiente após o vencimento de 8 ou 16 barras e a latência, dentro do atraso configurado. Sem cobertura, a posição continua indicada como pendente. `coveragePct` é a fração dos recibos com ida, volta e funding cobertos. O P&L e o PF agregados usam essas operações após taxas e funding. PF sem perdas é apresentado como `null`, acompanhado das somas de ganhos e perdas. O drawdown compara o patrimônio marcado a cada observação e lançamento com o maior patrimônio anterior. Quando falta cobertura de funding ou permanece uma saída pendente, ele é apresentado como `null`. Candles por si só são insuficientes para este ensaio de profundidade.
