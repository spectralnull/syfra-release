# Pesquisa pelo console do Syfra

[Documentação](../README.md#operação) · Operação

[Reiniciar o Factory](#reiniciar-o-factory) · [Campanhas salvas](#campanhas-salvas) · [Importar .alg](#transportar-uma-carteira-ou-estratégia-do-algomaker) · [Destino](#escolher-onde-executar) · [Paper](#campanhas-paper-com-ordens-simuladas) · [Perfil](#perfil-e-resultado) · [Configuração](#instalação-e-configuração) · [Exemplos](#outras-pesquisas-pelo-console) · [Recibos](#recibos-e-validação)

No rodapé, escreva `/pesquisa` no prompt `>_` ou abra **Actions → Nova pesquisa**. Confira a conta ou carteira indicada ao lado do título. O botão com a engrenagem abre a configuração do agente e do MCP.

1. Escreva a tese ou selecione um exemplo e clique em **Usar exemplo**. Se o campo já tiver conteúdo, confirme a substituição ou cancele para manter o texto.
2. Para acrescentar regras, abra **Perpétuos TradFi**, **Take Profit · ROI** ou **Ordens e alvo do Paper**, conforme o destino e a tese. Use **Aplicar ao texto** e revise o trecho inserido. Uma marca de verificação identifica o bloco no texto. Abra o painel novamente para editar ou remover o bloco. Apenas o texto da tese segue para o agente.
3. Confira o contador de bytes UTF-8 e o destino antes de **Enviar pesquisa**. No campo de texto, **Enter** envia e **Shift+Enter** insere uma linha. Durante o replay, volte à fonte local antes de enviar.
4. Consulte **Pedido atual** para ler o recibo ou responder ao agente. **Nova pesquisa** retoma o rascunho mesmo depois de consultar **Campanhas salvas**. A resposta em edição fica separada da tese.

Clique em outra janela ou em **Minimizar pesquisa** (−) para recolher o console. O botão **/pesquisa** na linha de comandos restaura o rascunho, a resposta em edição ou o recibo do pedido. Você pode acompanhar o Factory e o Monitor enquanto o pedido é processado.

Para uma estratégia independente em Paper, descreva os indicadores, as entradas e as saídas no texto. O exemplo **Catálogo AlgoMaker · Supertrend** mostra como pedir uma busca com parâmetros decimais. Confira os predicados, a direção, as janelas, a carteira e os custos na prévia. Consulte o [guia de composição pelo catálogo](../referencia/composicao-nativa.md).

Para preparar a **OCC EMA V1 em Paper**, selecione a carteira Paper na barra superior. Em **Nova pesquisa**, escolha **OCC EMA V1 · 15m · Stop and Reverse** na lista de exemplos e clique em **Usar exemplo**. Confira o nome da carteira e envie o texto. A prévia deve indicar catálogo completo Bybit Linear USDT, EMA 726, 3.630 candles de aquecimento, 90 dias UTC completos, 100 USDT por teste, 1× e quatro núcleos. Responda `confirmo` somente para iniciar a campanha. Consulte o [contrato de reversão](../referencia/stop-and-reverse.md).

Se o texto pedir uma conta diferente da selecionada, o Syfra verifica o destino antes de pedir esclarecimentos sobre o dimensionamento. A corretora que fornece os candles pode ser diferente do destino da execução. Se um pedido anterior ficou bloqueado por divergência de conta, confira a seleção original e o destino indicado pelo texto. Abra **Nova pesquisa** na conta correta. O pedido antigo conserva seu histórico. Editar a tese mantém a campanha em execução.

```text
/pesquisa Use Liquidity Sweep da QuantInsight por pivôs de preço, em 15m LAST.
Pesquise todos os perpétuos cripto USDT da Bybit. Capital inicial por backtest
de 2.500 USDT, PF líquido > 1,5 e drawdown máximo ≤ 10%. Use 3 núcleos.
```

Em **Settings → /pesquisa · Agente e MCP**, selecione Codex ou Claude Code e, se desejar, informe o modelo. A configuração inicial usa Codex com o MCP oficial do AlgoMaker. Para conectar seu servidor, selecione **MCP personalizado**, cole a URL Streamable HTTP e salve. Uma lista de ferramentas vazia disponibiliza todas as ferramentas desse servidor ao agente. Você pode restringir o acesso pelos nomes publicados pelo MCP ou escolher **Sem MCP externo**.

A configuração é local ao perfil de dados do terminal. O primeiro envio grava o agente, o modelo e a seleção de MCP junto ao pedido. Esclarecimentos e reenvios conservam essa escolha. O agente consulta as capacidades do motor instalado, interpreta a tese e chama a ferramenta MCP `iniciar_pesquisa` do syfra com o perfil tipado. No mesmo ambiente Python da pesquisa, o Factory compila as expressões nativas de entrada do AlgoMaker para a saída solicitada, com as regras long/short da QuantInsight e o dimensionamento solicitado. O serviço registra a versão do motor, o hash da regra e o hash dos modelos. O controlador pode então iniciar ou retomar a campanha.

Em **2:research → Actions → Pesquisa**, acompanhe o UUID, o período UTC, o perfil efetivo e a revisão aceita pelo controlador. A aba **Operação** mostra o Factory e o Monitor em linhas separadas. Se o agente fizer uma pergunta, **Responder no console** continua o mesmo pedido. Um conflito de revisão, uma campanha diferente em execução ou uma falha do interpretador fica registrado para retomada pelo operador.

## Reiniciar o Factory

Para trocar a configuração de uma mineração, abra **2:research → Actions → Operação → Encerrar campanha** e confirme. O controlador encerra a seleção e solicita a parada do worker daquela mineração. O editor abre uma nova `/pesquisa` e libera o envio quando o worker anterior solta o bloqueio. Você pode escrever a tese durante a parada. Ao recarregar a página, **Nova pesquisa** reabre o editor.

Os recibos, resultados já gravados e checkpoints continuam disponíveis para consulta ou replay. O Monitor e o executor continuam gerenciando posições abertas. Para abrir posições live com uma nova pesquisa, autorize a campanha correspondente.

O comando `/pesquisa` abre **Nova pesquisa** e recupera o rascunho da sessão, mesmo com um pedido anterior bloqueado. Cada nova tese recebe uma identificação de mineração própria, inclusive quando repete o período e os parâmetros. **Pedido atual** recupera o recibo anterior. **Campanhas salvas** permite selecionar um perfil já aceito por período, destino e identificador. **Iniciar campanha selecionada** recupera o perfil interpretado, o período original e os checkpoints sob um novo recibo. Se outra mineração ocupar o Factory da mesma conta, a troca encerra esse worker. As campanhas das outras contas seguem em execução. O mesmo seletor está disponível em **Actions**.

## Campanhas salvas

Em **2:research → Actions → Campanhas salvas**, selecione a campanha que deseja gerenciar.

- **Renomear** grava um nome de exibição no catálogo local. O identificador da pesquisa continua disponível nos detalhes.
- **Exportar campanha (.json)** baixa a tese, os esclarecimentos, o período, o perfil de backtest e os parâmetros de execução gravados. Quando o Factory já publicou resultados, o arquivo inclui o progresso e as estratégias aprovadas com suas métricas. Durante a mineração, esses resultados são parciais.
- **Excluir** remove a campanha da lista de salvas após confirmação. Os recibos, os resultados do Factory e o histórico de execução continuam disponíveis. A campanha selecionada pelo controlador pode ser renomeada e exportada. Para excluí-la, é preciso que o controlador já tenha liberado a seleção, por exemplo após o início de outra campanha.

## Transportar uma carteira ou estratégia do AlgoMaker

Em **Campanhas salvas → Databank · .alg**, escolha o Databank na máquina que hospeda o syfra. Essa seleção é independente da conta da topbar. Para levar a tese, o perfil e os resultados de uma pesquisa do syfra, use **Exportar campanha (.json)** na aba de campanhas.
Para reproduzir uma estratégia ou carteira inteira sem mineração, consulte [Carteiras AlgoMaker](../referencia/alg-carteiras.md).


1. Selecione o arquivo e clique em **Importar .alg**. Para o Pole Position completo, escolha `Pole_Position_carteira.alg`. Ele contém a carteira e as definições dos 165 setups. O recibo mostra quantas referências foram conferidas no Databank de destino e o SHA-256 para comparar com o manifesto da origem.
2. Para levar um registro a outro AlgoMaker, selecione a carteira ou um setup e clique em **Exportar .alg**. A exportação segue as permissões da instalação local do AlgoMaker. Em outra máquina, importe o arquivo em um Databank compatível.
3. Para avaliar o registro, clique em **Testar no Factory**. O teste usa as regras, o instrumento, o intervalo e o dimensionamento salvos em cada setup. Por padrão, usa o período original de cada um. Para testar outra janela, abra **Período do teste** e indique as datas em UTC. Confira os resultados por estratégia e a cobertura dos candles efetivamente disponíveis.

Para ativar a licença usada pelo Databank, abra a engrenagem da topbar e selecione **Settings → Licença do AlgoMaker**. Digite a **Chave de licença** e clique em **Ativar licença**. Confira **Exportação .alg** nessa mesma seção para saber se o plano permite o download da carteira.

O `.alg` contém referências aos dados. A máquina de destino precisa dos históricos dos contratos e intervalos utilizados. O syfra usa o Python do AlgoMaker instalado no host, configurável por `ALGOMAKER_PYTHON`. A integração foi verificada com a versão 0.0.219. Os arquivos completos podem ter até 32 MiB.

Uma importação íntegra confirma que os membros e suas definições foram gravados. Nos resultados individuais do teste, confira a cobertura do histórico e as pendências de compatibilidade com o Monitor. A conta, a margem e a autorização para operação pertencem ao destino.

## Escolher onde executar

O editor captura a seleção da topbar ao enviar a tese. Para escolher outro destino, acrescente uma frase como `Execute em paper.` ou `Execute na BingX usando a conta Atlas.`. Se a frase indicar outra conta, a opção **Revisar em…** leva o rascunho até ela para envio. Quando outra conta já estiver em campanha, confirme as CPUs escolhidas ou volte para editar a tese. O recibo conserva essa escolha ao trocar a topbar, recarregar a página ou retomar o pedido. A Bybit Linear citada no universo da pesquisa continua fornecendo os dados e sinais para os três destinos.

| Destino | Como iniciar |
| --- | --- |
| Paper | Selecione a carteira em Configurações. Ao aceitar o perfil, o controlador inicia o Factory e o Monitor com o saldo e as posições dessa carteira. |
| Live · Bybit | Selecione a conta e o ambiente. Para definir o spread do Monitor, inclua **“Use spread máximo de 20 bps no livro da Bybit para novas entradas do Monitor.”** O recibo mostra o valor solicitado. Confira o teto em **Proteções de preço** e autorize a política para a conta. |
| Live · BingX | Revise e autorize a política para a conta BingX. O alcance inclui pares equivalentes que entrarem na interseção atualizada das duas corretoras. O Factory pesquisa todo o universo Bybit solicitado. O adaptador registra o spread do livro e emite aviso acima de 5 bps. Para limitar novas entradas do Monitor, inclua **“Use spread máximo de 6 bps na BingX”** e confira o valor em **Proteções de preço** na autorização. A igualdade com o teto é aceita. As saídas da campanha independem desse teto. A IOC usa o slippage publicado pela campanha. |

Para pedir o acompanhamento passivo, inclua **“Use GTC passiva com Chase nas entradas do Monitor na BingX.”** A primeira compra fica 0,20% abaixo do bid e a primeira venda, 0,20% acima do ask. A ordem acompanha o melhor preço do mesmo lado até o prazo do sinal. O recibo vincula o modo à conta e à campanha. [Modo de entrada e autorização em campanha existente](operar-execucao.md#entradas-do-monitor-na-bingx-com-gtc-passiva).

Para o sweep de 3R com execução na BingX, um exemplo é **“Use entrada a mercado no Monitor da BingX. Use stop no extremo do candle de sweep da Bybit e alvo a 3R do preço médio executado na BingX. Use GTC com Chase contínuo no alvo.”** O stop é anexado à entrada e dispara a mercado. A realização usa uma ordem limite, cujo preço preserva os 3R. O Chase acompanha o livro quando o alvo é atingido. Sem pedido de Chase, a ordem limite do alvo fica fixa. Confira os modos de entrada e saída na autorização da conta.

Para exigir 5× em cada contrato, escreva **“Use alavancagem padrão de 5x por ativo”**. Na revisão live, confira **Alavancagem exigida por contrato · 5×**. O Monitor pode abrir a entrada quando a corretora confirmar 5× para o contrato e lado do sinal. **“Use alavancagem máxima de 5x”** também permite operar contratos configurados abaixo de 5×. A pesquisa registra a condição na autorização. O ajuste da alavancagem dos contratos é feito na corretora.

Se houver mais de uma conta compatível e a seleção da topbar não resolver a escolha, o console pede o ID ou apelido. O executor verifica a conexão e vincula a autorização live pelo editor ao pedido, à campanha, à política, à conta e ao ambiente. O capital por backtest configura cada simulação. No live, confira na autorização a unidade do limite por entrada. O modo padrão limita o valor nominal. O modo por margem reserva uma parcela do saldo do Monitor para cada vaga. [Contas e política de execução](operar-execucao.md#política-publicada-pelo-factory).

Ao aceitar uma pesquisa live, o syfra verifica a seleção e inicia o serviço local `syfra-execution` para a conta correspondente. O recibo informa se o serviço precisa de intervenção. A autorização de ordens fica disponível no editor após a conciliação e a publicação da política da campanha.

Para combinar a tese com confirmações técnicas, descreva o indicador ou peça ao agente que escolha candidatas. Ele pode consultar os parâmetros e a gramática do AlgoMaker pelo MCP, compilar a combinação com o sweep e iniciar a pesquisa. O recibo identifica as famílias, os parâmetros e a duração de treino efetivos. A comparação com sweep isolado usa o mesmo período, saída e custos. O resultado histórico inclui funding realizado da Bybit. Tanto `<` quanto `≤` estão disponíveis para drawdown. [Especificação original da tese e dos critérios](../historico/mineracao-sweep-indicadores.md)

## Campanhas Paper com ordens simuladas

Escolha a carteira Paper na topbar e abra `/pesquisa`. Em **Ordens e alvo do Paper**, escolha o método de entrada e o de saída por tempo ou alvo. Para uma saída por risco/retorno, também é possível escolher o método do stop e o alvo em R. **Aplicar ao texto** escreve as escolhas no rascunho para revisão. Também é possível descrevê-las diretamente no texto. A campanha guarda o ID da carteira ao ser aceita. Mudar a carteira em exibição preserva o destino das ordens daquela campanha.

| Método | Comportamento no Monitor paper |
| --- | --- |
| Market Order | Simula a compra pelo ask ou a venda pelo bid da Bybit, aplicando o slippage do modelo. |
| Limit Order (GTC) | Coloca a ordem no melhor preço do próprio lado e aguarda uma cotação posterior executável. |
| Chase Order único | Permite um reajuste da ordem passiva quando muda o melhor preço do próprio lado. |
| Chase Order contínuo | Reavalia o limite a cada nova cotação observada enquanto a ordem estiver aberta. |

O prazo de entrada vale também para uma GTC ou um Chase pendente. O limite de spread é aplicado às novas entradas. Na saída por risco/retorno, o Monitor fixa o stop no extremo do candle de sinal e calcula o alvo a partir do fill simulado. Para uma compra a 100 com stop em 98, um alvo de 6R fica em 112. Para uma venda a 100 com stop em 102, o alvo fica em 88.

O preço LAST da Bybit aciona o stop. O método padrão é Market Order. Se você escolher GTC ou Chase para o stop, o alvo fica suspenso desde o disparo. A posição e sua margem permanecem abertas até o fill, inclusive se o preço voltar. Ao encerrar a posição pelo alvo ou pelo stop, o Monitor cancela a proteção restante. Em saídas por tempo, o método de saída escolhido é acionado no vencimento.

Uma tese de Liquidity Sweep pode usar este trecho para definir a execução.

> Use a carteira paper 00-paper-wallet selecionada na topbar. Entrada com Market Order. Saída com Chase Order contínuo. Use stop na mínima do candle de sweep na compra e na máxima na venda. Fixe o alvo em 6R a partir do preço executado, sem saída por número de candles. Divida a margem dedicada ao Monitor em 20 parcelas iguais, com até 20 posições simultâneas. Use alavancagem simulada de 10×. Para novas entradas, exija spread máximo de 15 bps na Bybit e admissão em até 120 segundos do fechamento do candle.

Em uma carteira de 1.000 USDT com 20 vagas, uma vaga começa com até 50 USDT de margem. A 10×, o nominal fica próximo de 500 USDT após reservar a taxa de entrada e arredondar a quantidade ao passo do contrato. Ordens em espera também consomem vaga e reservam margem. Em **3:flow → Executions → Orders**, consulte a margem disponível e comprometida, o método, a finalidade, o limite e o estado de cada ordem simulada. **Fills** mostra as execuções e **Positions** mostra o risco e os níveis de proteção das posições abertas.

O Monitor observa o bid, o ask e o LAST públicos da Bybit. O Factory dispõe de candles históricos e usa um livro simulado de dois ticks de spread no teste fora da amostra. Para ordens passivas, usa também candles LAST de um minuto e considera apenas observações posteriores à colocação da ordem dentro do prazo aplicável. Os dois ambientes aplicam as mesmas regras de sinal e de risco. A sequência de cotações, a profundidade real e a posição na fila histórica de ordens podem produzir fills diferentes.

## Sweep V6-A em Paper

No exemplo **Sweep V6-A · 15m** do editor, escolha as saídas e informe um piso de trades apenas se quiser aplicá-lo. A memória V6-B serve para observação. Consulte o [fluxo do Factory e do Monitor](../referencia/sweep-v6.md).

O [guia de auditoria e validação](../validacao/sweep-v6-validacao.md) descreve a reconciliação dos livros, o controle aleatório, os cortes de formação e a simulação de uma carteira compartilhada. O estudo roda isolado das campanhas ativas.

## Perfil e resultado

| Parâmetro | Comportamento |
| --- | --- |
| Universo | Catálogo datado dos perpétuos cripto lineares USDT da Bybit. A seleção para execução BingX é independente. |
| Regra | Pivôs de preço confirmados na série LAST do sinal. O padrão é 15m. Em Paper, o sweep isolado também aceita 2h. Na compra, a mínima atravessa a borda inferior e o candle fecha acima da borda superior da zona. Na venda, a máxima atravessa a borda superior e o fechamento fica abaixo da borda inferior. A contagem de pivôs sobrepostos determina a prioridade, com distância à abertura como desempate. |
| Capital por backtest | Padrão de 1.000 USDT para cada simulação de contrato e variante. A carteira paper selecionada conserva capital, caixa, fills e posições. |
| Posições simultâneas | “Abra até 3 posições simultâneas” define o limite de 3 contratos. Ao autorizar um novo perfil live com mais de uma posição, o orçamento efetivamente disponível se divide em parcelas iguais, com reserva para taxas e respeito ao nominal máximo por ordem. O recibo registra o limite. |
| Margem por vaga no live | “Divida a margem dedicada ao Monitor entre até 10 posições e aplique a alavancagem de cada contrato.” Na autorização, confira a margem total, a margem máxima por vaga e a alavancagem permitida. |
| Margem fixa por posição na BingX | “Use 20 USDT de margem por posição, até cinco posições.” A instrução também vale como resposta ao esclarecimento. Para financiar as cinco vagas, reserve 100 USDT para o Monitor. O recibo separa essa margem do nominal do backtest. |
| Nominal por entrada | Padrão do preset de 250 USDT por posição. Para mudar na tese, escreva, por exemplo, “Use nominal por entrada de 75 USDT”. O campo `fixedQuoteUsdt` define o valor em `RiskConfig.fixed_quote` no AlgoMaker. O backtest e o dimensionamento nominal padrão usam esse valor. |
| Aprovação | PF líquido estritamente maior que o limite (padrão 1,20) e drawdown percentual menor ou igual ao teto (padrão 20%). Factory e Monitor comparam as frações exatas. Um ledger incompleto ou sem perdas para estimar PF finito recebe `UNAVAILABLE`. |
| Período e variantes | De 1 a 365 dias UTC completos de avaliação (padrão 30), mais o aquecimento da série do sinal. O fim exclusivo é a data UTC da recepção do pedido. O padrão testa saídas após 8 ou 16 barras. Para sweep isolado com destino live Bybit ou BingX, peça stop fixo no extremo do candle de sinal da Bybit e alvo de 3R a partir do preço médio executado na corretora de destino. O recibo publica `exitMode=sweep_wick_3r`. Na Bybit a entrada usa limite IOC. Na BingX pode ser limite IOC ou a mercado. |
| Prazo da entrada | Informe a duração a partir do fechamento do candle, por exemplo “até 120 segundos” ou “até 1 hora”. A pesquisa encaminha o valor em segundos (120 ou 3600). O padrão é de 30 segundos. O método de ordem Paper determina a simulação da execução após o fechamento. |
| CPU | O número solicitado define a afinidade física e a quantidade de workers do Factory. O padrão é três. O manifesto informa o limite disponível no host, até oito. |

Em **/pesquisa**, selecione **Liquidity Sweep · 2h** em **Exemplo** e clique em **Usar exemplo** para preencher um rascunho Paper. Você também pode escrever `Use somente o Liquidity Sweep da QuantInsight em candles fechados de 2 horas da Bybit Linear LAST. Execute em Paper na carteira 00-paper-wallet.` O perfil registra `timeframe: "2h"`. As barras fecham às 00h, 02h, 04h e assim sucessivamente em UTC. Uma janela de admissão de 120 segundos começa no fechamento de cada barra. No histórico completo, o aquecimento de 384 barras equivale a 32 dias em 2h e a quatro dias em 15m.

Aprovações podem chegar ao Monitor enquanto outros contratos ainda estão em avaliação. Em paper, a primeira entrada exige um fechamento posterior à inscrição da estratégia, sinal válido e recursos na carteira. Em live, o Monitor publica os sinais para o executor autorizado e continua administrando as saídas de posições paper anteriores. Quando a mineração termina, o Monitor continua avaliando novos fechamentos.

O ID da campanha incorpora o catálogo e o perfil. As novas pesquisas incluem a versão da política live no perfil. No preset Sweep, os 10× publicados são o limite superior para a escolha de alavancagem da conta de execução. Reenviar uma tese de uma campanha antiga a 1× gera um novo ID, mesmo no mesmo dia e com parâmetros científicos idênticos. **Retomar Factory** na seleção antiga retoma os checkpoints e conserva os limites originais. A inscrição de uma conta live continua vinculada à campanha e à política que o operador autorizou. [Carteiras e execução](operar-execucao.md).

## Instalação e configuração

A interface usa a ponte local do Vite e o runtime Python do repositório irmão. No Linux, o host precisa de systemd de usuário para os workers, do motor AlgoMaker e do checkout QuantInsight usado pelo Factory. A interpretação requer bubblewrap (`bwrap`) e o executável do agente escolhido no PATH da ponte local. O agente recebe a tese, os esclarecimentos e o manifesto do Factory. O MCP personalizado recebe os argumentos das ferramentas que o agente chamar. O motor local do AlgoMaker fornece as capacidades e a ferramenta interna do syfra registra o pedido junto ao controlador.

Use a identidade Linux que executa o terminal. O Settings indica a presença do CLI e da credencial no host. O provedor verifica a validade da credencial ao processar a solicitação.

| Integração | Configuração no host |
| --- | --- |
| Codex CLI | Use o login do CLI em `~/.codex/auth.json` ou configure `SYFRA_RESEARCH_CODEX_API_KEY`. Para outro diretório de login, defina `SYFRA_RESEARCH_CODEX_HOME`. |
| Claude Code | Use o executável nativo Linux `claude` e o login em `~/.claude/.credentials.json`. Também é possível configurar `SYFRA_RESEARCH_CLAUDE_API_KEY` ou `SYFRA_RESEARCH_CLAUDE_OAUTH_TOKEN`. Para outro diretório de login, defina `SYFRA_RESEARCH_CLAUDE_HOME`. |
| MCP com bearer | Defina `SYFRA_RESEARCH_MCP_URL` com a mesma URL gravada no Settings e `SYFRA_RESEARCH_MCP_TOKEN` com o token dedicado ao servidor. Use HTTPS para um servidor remoto ou HTTP para um endereço de loopback. |

Forneça as variáveis ao processo que serve o terminal. O CLI roda em um diretório isolado. Os MCPs internos recebem uma autorização temporária por pedido e a interpretação tem prazo de 120 segundos. [Codex CLI e MCP](https://developers.openai.com/codex/mcp/) · [Claude Code CLI](https://code.claude.com/docs/en/cli-reference) · [MCP no Claude Code](https://code.claude.com/docs/en/mcp).

Consulte a [configuração do runtime e das fontes](../arquitetura/visao-geral.md#configuração-e-estado) e [confirme a origem do QuantInsight Lite](../validacao/validacao-continua.md#confirmar-a-origem-do-quantinsight-lite). Para conferir as capacidades anunciadas pelo controlador local, use a raiz do Syfra.

```sh
workers="${SYFRA_STRATEGY_RUNTIME_DIR:-../zustmme}"
python3 -B "$workers/ops/control.py" --state-dir "${SYFRA_STRATEGY_STATE_DIR:-../zustmme/.state}" capabilities
```

Para investigar uma instalação anterior, consulte o [histórico de integração dos workers](../historico/integracao-workers.md#integração-de-pesquisa). A sequência de patches depende da revisão de origem.

## Outras pesquisas pelo console

### Market Structure Shift da QuantInsight

Em `/pesquisa`, escolha o exemplo **Market Structure Shift · 15m** com destino **Paper** ou **Live · BingX**. O preset `market_structure_shift@1.0.0` usa `QI_MSS`, perfil Balanced e confirmação pelo fechamento de perpétuos Bybit Linear USDT. Cada barra fechada com `valid=1` só sinaliza se publicar o pulso `bullish_mss` ou `bearish_mss`. BOS, pavio e direção persistente ficam fora da regra. O Monitor grava o sinal por campanha, contrato e fechamento.

Cada teste por contrato e variante de saída por tempo começa com 100 USDT. O simulador dimensiona a entrada com o saldo disponível após o resultado das operações anteriores, a taxa de entrada e o passo de quantidade. O recibo conserva os dias fora da amostra e a comparação de drawdown solicitada.

Para abrir posições simuladas com MSS, peça ordens do Monitor na carteira Paper selecionada. Em uma campanha de referência já ativa, pause o Monitor, salve os métodos de entrada e saída em **Actions** e retome o Monitor. A admissão começa nos fechamentos posteriores à retomada. Por padrão, as ordens Paper são a mercado, com alavancagem 1× e até cinco vagas. Cada vaga comporta até um quinto do capital disponível para dimensionamento da carteira, limitado pela margem livre. O Monitor usa a saída por tempo da variante aprovada e o prazo de 120 segundos após o fechamento.

Na BingX, revise a conta e sua alocação em **Settings → Execution**. A campanha admite até cinco posições. Cada entrada usa até um quinto da margem dedicada, conforme a disponibilidade da conta e a alavancagem vigente do contrato e do lado. A admissão exige spread de até 15 bps no livro da BingX e fecha 120 segundos após o candle de sinal. A execução de ordens depende da autorização da conta selecionada.

### Estudo histórico de clusters OMEX, Position Flow e MSS

Selecione **Paper**, abra `/pesquisa` e envie a tese de clusters OMEX com rejeição, continuação, funding, Position Flow e estrutura de 2h. O perfil `omex_heatmap_position_flow_mss@1.0.0` gera 16 variantes e publica o relatório no próprio recibo. O estudo usa velas fechadas de 15m da Bybit, pivôs de 2h e uma janela de 120 segundos a partir de cada fechamento autorizador.

Configure `SYFRA_OMEX_URL` com a origem HTTP loopback do túnel ou com sua rota `/health/ready`. O Syfra busca as publicações dos clusters pelo cálculo histórico de `liquidity_cluster`. Consulta `/v1/terminal/derivatives/bybit-spread/history` e `/v1/terminal/derivatives/position-flow/history` para os fechamentos autorizadores e junta as respostas por `symbol` e `cutoff`. Os lotes cobrem até 96 cortes de 15m no intervalo UTC `[start, end)`.

O Syfra usa a mesma origem HTTP do túnel para ler os candles Bybit de `/v1/terminal/market/ohlcv` com `closedOnly=true` e o funding realizado de `/v1/terminal/market/funding-history`. As duas consultas usam `venue=bybit`, `product=perpetuals` e as datas do estudo. A estrutura de 2h usa candles nativos ou grupos completos de oito candles de 15m e pivôs confirmados com duas velas de cada lado.

O estudo usa dois dias anteriores ao treino para identificar o primeiro toque. A calibração padrão usa os 30 dias anteriores ao teste de 30 dias UTC completos. O relatório apresenta os cortes comparáveis por variante e os horários observados. A medida de execução usa entrada referenciada no bid/ask, marca oito velas de 15m depois do fechamento autorizador e taxa de 5,5 bps por lado.

O spread histórico da API usa a última cotação observada **antes** do corte. O teste de referência usa o limite inclusivo `within_15bps`. Cortes anteriores à captura ou com valor nulo ficam sem validação do spread no corte. A simulação de execução usa os bid/ask observados após a autorização e dentro dos 120 segundos. A falta dessa evidência fica marcada com `missing_bbo`.

O resultado de referência mede a variação direcional entre o fechamento autorizador e a mesma marca futura. Para os candles e o funding REST históricos, o relatório preserva o horário da resposta quando retornado e usa o fechamento do candle e a liquidação do funding como relógios da comparação retrospectiva. O relatório usa cortes comuns aos filtros comparados e aceita Position Flow reconciliado com cobertura 2/2. A comparação causal exige registro da disponibilidade durante a janela de admissão. Com a ausência de Position Flow, a comparação de regra-base e funding continua nos cortes com funding histórico.

### SMA Crossover Long + RSI MA em Paper

Selecione a carteira Paper na topbar, abra `/pesquisa` e escolha **Exemplo → SMA Crossover · 2h → Usar exemplo**. Para testar um universo menor, liste os contratos no pedido, por exemplo, “Teste apenas BTCUSDT e ETHUSDT perpétuos da Bybit Linear”. O preset aceita taxas e slippage por lado em bps, datas conforme o período fora da amostra e os critérios de aprovação. Os padrões de custo são 5,5 bps de taxa e 2 bps de slippage por lado.

A estratégia registrada `sma_crossover_long_rsima@1.0.0` usa 1.000 candles fechados de 2h antes da primeira avaliação. Compra quando a SMA50 cruza acima da SMA100 e o RSI14 de Wilder supera sua própria média de 200 valores. O simulador aplica slippage ao fill. A referência do risco continua sendo o fechamento do sinal. O stop inicial fica a 2 ATR14, o alvo a 3R e o gatilho de breakeven a 1R.

O primeiro stop e alvo só entram em vigor no **fechamento do candle seguinte**. Nesse intervalo a posição simulada fica sem o bracket da estratégia. O Factory registra a cobertura do histórico e considera os eventos de funding durante a exposição. Consulte **Factory → Resultados por contrato** para ver aquecimento, candles avaliados, PF, drawdown, trades e motivo do resultado. Em **3:flow → Signals**, expanda o recibo para consultar os indicadores e os níveis planejados.

O supervisor e o Monitor devem anunciar `sma_crossover_protocol: 1` para admitir essa campanha. O destino suportado é Paper com histórico da Bybit Linear USDT. Uma execução live com proteção desde o fill exige uma política de saída própria e uma nova avaliação.

## Recibos e validação

Se uma versão antiga recusou o prazo da entrada, abra **Pedido atual → Reavaliar pedido**. A ação reenvia o texto original com o mesmo UUID e destino. Para usar prazos acima de 40 segundos, o supervisor e o Monitor instalados devem informar `research_window_protocol: 2` nos heartbeats. A preparação usa o compilador do AlgoMaker instalado. Uma recusa dele aparece no recibo com o motivo.

O registro de interpretação fica em `research/requests.sqlite3` dentro do diretório de estado. O primeiro recibo confirma que a ponte recebeu o pedido. O aceite do início vem do diário do controlador. Cada esclarecimento cria uma nova versão sob o mesmo UUID. Cada aba acompanha seu próprio pedido. Ao reabrir o syfra em uma janela nova do mesmo navegador e origem, ele busca pelo UUID o último pedido enviado. Enquanto faltar confirmação de entrega, o navegador conserva também o texto e a revisão para repetir o mesmo envio. O status observado dos workers informa se o início foi aplicado e qual componente continua pendente.

Para diagnosticar uma solicitação, use `GET /api/strategies/research/<UUID>` na origem local do terminal. O diário do controlador também pode ser consultado passando `{"requestId":"<UUID>"}` por stdin para `ops/control.py --state-dir ... receipt`. As falhas de autenticação do agente, indisponibilidade do modelo e problemas de isolamento aparecem no pedido.

```sh
npm test
npm run build
python3 -B -m unittest discover -s research/tests
python3 -B -m unittest discover -s execution/tests
```

Use as suítes `factory`, `monitor` e `ops` com o Python do AlgoMaker e a QuantInsight atualizada. Para o cálculo OOS independente, a suíte da QuantInsight é `tests/test_bybit_structure_factory.py`. Os testes usam armazenamento temporário e decisões controladas. [Comandos de validação dos workers](../arquitetura/strategy-feed.md#validação-local).
