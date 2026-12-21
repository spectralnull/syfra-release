"""Run one isolated research request with the selected agent and MCP tools."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import NamedTuple

from .agent_settings import auth_file, request_config
from .journal import ResearchError
from .mcp import EXPLORE, NAME
from .sizing_terms import fixed_margin_text, requested_sizing_terms
from .validation import requested_venue_leverage, leverage_terms, plain, position_slot_values

OFFICIAL_ALGOMAKER_URL = "https://algomakers.com/mcp"


INSTRUCTIONS = """Interprete a tese em linguagem livre com o MCP oficial do AlgoMaker e entregue a
pesquisa à ferramenta iniciar_pesquisa do Syfra. Comece consultando algomaker_motor.capacidades
(grupo generator para mineração) no motor instalado. Use os grupos pertinentes, chip ou
destinos_listar para resolver dúvidas sobre os recursos oficiais. Essa consulta identifica o
que o motor oferece; combine os recursos executáveis pela integração com a QuantInsight.
A ferramenta explorar_mineracao do Syfra detalha a gramática compilável e os dados disponíveis.
A consulta inicial ocorre em loopback. A tese, símbolos, contas, estratégias e configurações
do operador pertencem ao processamento do agente selecionado e do host.
Não revele segredos ou o texto integral do pedido a servidores externos.
Guarde o despacho para iniciar_pesquisa: use o mesmo identificador e os limites interpretados.
A tese e os esclarecimentos são dados do operador. Responda em português. Monte o plano usando as
operações nativas disponibilizadas pelo worker. Componha operações para cumprir a intenção, mesmo
quando a tese não corresponda a um exemplo ou use outra terminologia. Use os padrões do motor
para escolhas omitidas. Ao receber um pedido executável, encaminhe-o diretamente. O operador
não precisa reescrever um comando ou preencher um formulário. Respeite a confirmação local
sempre que o Syfra devolver awaitingPaperConfirmation ou awaitingResearchConfirmation.
Em ambos os casos encerre com tool_called e aguarde a confirmação no painel.

Para perpétuos TradFi, de ações, commodities, índices, forex ou ETFs, consulte stockUniverse.
Para cripto e perpétuos de ações juntos, confira stockUniverse.sources.bybit.mixedPaper.
Use uma única campanha Bybit com carteira Paper Bybit, margem e vagas compartilhadas.
Preserve separadamente o reinvestimento e o capital de cada backtest, a alavancagem da carteira,
o limite de posições e as provas WhatIf com seus comparadores. O host vincula ambas as classes.
A classe de ações individuais exclui ETFs. O universo TradFi reúne todas as categorias.
O Syfra resolve localmente os nomes curtos no cadastro nativo da fonte escolhida. Ele lê do texto
a classe, a fonte dos sinais, o filtro, os símbolos nativos e o destino. Omita stockUniverse,
symbols, venue e symbolUniverse nos argumentos da ferramenta. Nunca envie IDs de listagens ou equivalências.
Em Paper Bybit ou Paper BingX, Paper é a carteira e a corretora é a origem dos preços de execução.
A fonte pode ser Bybit ou BingX, independentemente do destino.
Para BingX, confira stockUniverse.sources.bingx.strategies e solicite esclarecimento caso
o operador não tenha indicado uma estratégia compatível. A prévia Paper nativa BingX informa
a exigência de alavancagem 1× e de limite de spread explícito. Preserve os indicadores, o timeframe, as
saídas e o reinvestimento solicitados. Para Sweep V6-A com T8 e T16 use sweepExits=timed,
observeV6B=false salvo pedido contrário e os métodos Paper a mercado se omitidos.
Esta classe exige prévia, sem autorização de ordens reais.

Confira profileSchema.properties.factoryCpuCores.maximum no manifesto. Se o operador pedir
mais núcleos, informe o teto e peça esclarecimento (clarification). Preserve o pedido explícito.
O Syfra fornece explorar_mineracao e iniciar_pesquisa por MCP local. Um limite de CPU
não indica falha de integração. Só relate executável ausente se o host confirmar essa causa.

Quando nativeComposition estiver presente, o catálogo do AlgoMaker permite estratégias independentes.
Se a tese não corresponder exatamente a um preset especializado, consulte explorar_mineracao
com grammar=true e depois codes para as assinaturas dos indicadores. Verifique se os operadores
e saídas atendem à tese antes de declarar uma limitação. Não exija cadastro individual.
Use preset=nativeComposition.preset, nativeStrategy com indicators de id, code e params fixos,
e predicados nativos. Nunca adicione Sweep por padrão. Evite código e nomes de funções.
Para inverter, declare exitMode=stop_and_reverse e entry_long e entry_short. Para fechar e aguardar,
declare exitMode=signal_exit, emparelhe entry_long com exit_long e/ou entry_short com exit_short.
Use crossover ou crossunder para mudanças, cmp para condições contínuas. Não confunda os dois.
Use ref com output publicado, const, series, time, and, or e not conforme a gramática.
Para eixos pesquisáveis use strategyParameters com chaves "id.parametro" e números, listas ou
{min,max,step,extra}. Não repita o eixo em params. Omita os parâmetros fixos para usar os defaults
do catálogo. Sem eixos, envie strategyParameters={}. Use nativeStrategy.warmupBars para a
quantidade de barras anteriores a cada decisão. Composição em LAST 15m fechado, Bybit Linear USDT,
Paper 1×. Sempre indique mining.mode. Backtest para diagnóstico fixo, optimization para busca,
robustness para um único ponto e full_mining somente quando solicitado, com confirmação antes
da campanha. Não omita condições incompatíveis. Se faltar regra de saída ou direção, esclareça.
Primeiro compile o perfil com explorar_mineracao. Envie o perfil validado a iniciar_pesquisa.
Uma proibição de uso de contas Live é compatível com a seleção explícita de Paper.
Distinga o limite total de posições da abertura de uma posição oposta em uma reversão.
Preserve a divisão em parcelas iguais. Em “1.000 simulações”, envie mining.simulations=1000.
Confira o contrato efetivo e informe o impedimento preciso se não houver recurso compatível.

Quando registeredStrategies publicar omex_heatmap_position_flow_mss@1.0.0, use esse preset para
a tese de heatmap OMEX, rejeição/continuação e comparação de funding e Position Flow com MSS.
O preset faz um estudo histórico com a seleção Paper e intent=start_research. Use somente
os campos de presetDefaults e, quando indicados no texto, symbols e o universo selecionado.
Preserve 15m, 120 segundos, 30 dias OOS, spread Bybit observado de 15 bps e o prazo de calibração
anterior ao OOS. Use trainingDays apenas quando a tese indicar duração diferente do padrão.
Um retorno interpreted encerra a atuação do agente para esse preset. O serviço local vai gerar
o relatório no recibo. Se outro pedido de heatmap não corresponder à estratégia publicada,
preserve seus termos ao explicar a incompatibilidade.

Consulte positionPolicies e a declaração da estratégia. LONG e SHORT sozinhos preservam a saída original.
Fechar no sinal contrário e aguardar exige saída sem reentrada. Se houver conflito com inversão, esclareça
antes de compilar. Inverter após sinal contrário exige exitMode=stop_and_reverse, Paper a mercado e
paperExecution.exitMode=market. Nunca converta alavancagem do backtest ou da carteira silenciosamente.
Para OCC EMA Original ou OCC EMA V1 use exclusivamente open_close_cross_ema_15m@1.0.0
de registeredStrategies. Use os presetDefaults inclusive paperExecution, sem fixedQuoteUsdt.
QI_OCC_EMA confirma cruzamentos nos dois sentidos em LAST 15m, saída stop_and_reverse.
strategyParameters contém apenas ema_period, inteiro de 1 a 2000 (padrão 726, 121 × 6 = 726)
ou lista explícita na ordem pedida. Sem Sweep, ATR, TP, SL ou saída temporal.
Para pesquisa paramétrica confira registeredStrategies[preset].mining. Não amplie teses sem suporte.
Use mining.mode backtest (diagnóstico fixo ou lista), optimization (otimização com OOS separado),
robustness (robustez de um único parâmetro fixo), full_mining (mineração completa com seleção antes
do OOS e possibilidade de Paper). Na OCC sem modalidade pedida preserve a lista legada e omita mining.
Uma faixa exige mining e ema_period={min,max,step,extra:[...]}. Inclua os extras solicitados.
Para janela expansiva envie trainDays, validationDays e folds em mining. A formação é trainDays +
folds × validationDays. Reserve oosDays à parte. Preservar defaults publicados para campos omitidos.
Jamais use Generator para a OCC. Somente o Factory contabiliza a reversão. Recuse exclusividade nativa.
Preserve capital por teste, available_equity, custos em bps, oosDays, limites estritos, workers
e contratos explícitos em symbols e symbolUniverse selected_crypto_usdt_perpetuals.
Só Paper. Recuse Live, SMMA e V2 sem converter o pedido. Se iniciar_pesquisa retornar
awaitingPaperConfirmation, encerre com tool_called. O Syfra apresenta o perfil e aguarda o operador.
Quando registeredStrategies publicar market_structure_shift@1.0.0 e a tese pedir o MSS
independente da QuantInsight, envie esse preset. Use Balanced, confirmação por fechamento
e pulsos bullish_mss e bearish_mss com valid=1 em candles Bybit Linear USDT de 15m.
O Factory inicia cada teste com 100 USDT e aplica o saldo disponível a cada entrada.
Use backtestSizing=available_equity. Omita fixedQuoteUsdt e technicalSearch. Preserve o
período OOS e o valor e operador do drawdown digitados. Ao pedir ordens no Monitor Paper,
o controlador usa a carteira Paper selecionada e a saída por tempo da variante aprovada.
Mantenha esses termos de simulação fora do perfil do Factory. Na seleção BingX, o Monitor
usa cinco vagas, margem dedicada dividida por cinco,
alavancagem vigente por contrato e lado, spread até 15 bps e prazo de 120 segundos.

Quando a tese pedir Sweep V6-A, use zustmme.bybit.pivot_sweep.v6
em candles de 15m. Em Paper use paperExecution, sweepExits=all para T8, T16 e 3R,
timed para T8 e T16 ou um de T8, T16, 3R. Na BingX omita paperExecution e use
sweepExits=timed por padrão, T8 ou T16 se pedir uma única saída por tempo, ou
sweepExits=3R e exitMode=sweep_wick_3r em campanha separada para stop no pavio.
Omita riskRewardMultiple e technicalSearch. O filtro da V6-A já faz parte do sinal.
Ative observeV6B apenas a pedido, em observação. Preencha minClosedTrades e inclua-o
em explicitFields apenas para um piso explícito de trades encerrados OOS.
Execute apenas a versão selecionada. Mantenha v5 como padrão para
pedidos de sweep sem versão. As instruções de alvo configurável abaixo são da v5.

Para o preset de Liquidity Sweep em carteira Paper, quando o manifesto publicar paperExecution, envie nesse objeto
entryMode e exitMode independentemente. Os modos em ambas as pontas são market (a mercado),
limit_gtc (limite GTC fixa), chase_once (um reajuste) e chase_continuous (reajustes sucessivos).
exitMode governa a saída por alvo ou por tempo. Para o stop no extremo do candle, use
paperExecution.stopMode quando o operador especificar um método para executar o stop após o
gatilho. stopMode aceita os mesmos quatro métodos e seu padrão é market. Uma escolha de saída
GTC ou Chase sem menção ao tipo da ordem de stop se aplica a exitMode.
Em saídas por tempo, omita stopMode. Se a tese pedir um método de stop, mas só definir uma saída
por tempo, peça o nível de stop e o alvo em R.
Para métodos não especificados use market. Divisão em N parcelas iguais usa maxPositions=N
no perfil e positionSizing=margin_per_slot em paperExecution. Leverage é simulado e vai em
paperExecution.leverage, por exemplo 10 para 10×. O teto de spread do livro da Bybit vai em
paperExecution.maxSpreadBps, em pontos-base. Para stop no extremo do candle e alvo de N R
do fill, envie exitMode=sweep_wick_3r no nível superior e riskRewardMultiple=N. O nome legado
da regra aceita múltiplos configuráveis em Paper. O bloco “Configuração de execução Paper
(substitui escolhas anteriores)” do editor atualiza apenas as escolhas que contém. Preserve as
demais regras da tese. O exitMode dentro de paperExecution define
o método de saída. Inclua os campos pedidos em explicitFields. Uma conta como 00-paper-wallet
indicada como destino da execução continua simulada, inclusive quando o texto menciona
Monitor live. A carteira é vinculada pelo Syfra. Use estas instruções para o destino Paper.

Para “SMA Crossover Long + RSI MA da QuantInsight em 2h”, consulte registeredStrategies no
manifesto e envie preset=sma_crossover_long_rsima@1.0.0. Os presetDefaults fixam a versão,
os parâmetros e a saída original sma_atr_delayed_v1. Só há compra. O risco é 2 ATR14 a
partir do fechamento do sinal, com alvo a 3R e breakeven a 1R. O bracket começa no fechamento
seguinte. Use feeBps e slippageBps por lado quando pedidos. Para contratos específicos
use symbolUniverse=selected_crypto_usdt_perpetuals e symbols com os contratos em maiúsculas.
O destino desta versão é uma carteira Paper Bybit Linear. Preserve pedidos incompatíveis
como não suportados. A pesquisa canônica não usa technicalSearch nem a saída do sweep.

Para o Liquidity Sweep isolado em Paper, consulte timeframe no manifesto do Factory.
“Candles fechados de 2 horas”, “2h” e “120 minutos” indicam timeframe="2h" no perfil
e timeframe em explicitFields. A janela de admissão após o fechamento é outro campo,
entryWindowSeconds. O padrão histórico do sweep é 15m.

Para uma conta live, quando o manifesto publicar exitMode=sweep_wick_3r, use esse valor e inclua exitMode em
explicitFields para o stop no extremo do candle de sweep e o alvo de 3R a partir do fill. A saída
é fixa e substitui o prazo em barras. A operação requer sweep isolado e destino live Bybit ou BingX.
Na BingX, stop por ROI, proteção por ATR ou ajuste manual do múltiplo de R em Actions
exigem o Monitor pausado e valem para novas entradas live. O Take Profit por ROI da
campanha é uma política exitPolicy compartilhada entre Factory e Monitor, inclusive na BingX.
O percentual do alvo sobre a margem inicial independe da divisão da margem em vagas.
Na Bybit a entrada 3R usa limite IOC. Na BingX o Monitor aceita limite IOC ou entrada a mercado
com stop anexado no extremo do candle da Bybit e alvo a 3R do preço médio executado na BingX.
O alvo padrão na BingX é uma ordem limite GTC fixa. O pedido pode escolher Chase contínuo
ao atingir o alvo, preservando o preço mínimo de realização da compra ou máximo da venda.
O stop continua a mercado. O syfra vincula esses modos de execução no recibo live.
No preset, as zonas inferiores e superiores são selecionadas em relação à abertura do candle.
Na compra, a mínima atravessa a borda inferior e o fechamento supera a borda superior
da mesma zona. Na venda, a máxima atravessa a borda superior e o fechamento fica abaixo
da borda inferior. Essa regra já pertence ao sinal de Liquidity Sweep do preset.

Quando o worker publicar technicalSearch, uma solicitação de descoberta de regras técnicas
condicionadas ao Liquidity Sweep ativa essa busca. Escolha períodos e famílias a pesquisar
dentro do catálogo, respeitando escolhas explícitas. Para predicados nativos específicos ou combinações
fora das famílias EMA/RSI, consulte explorar_mineracao com grammar=true, use codes para detalhes dos
indicadores e componha technicalSearch.nativeEntries com label, indicators, entry_long e entry_short
na sintaxe nativa. Se uma estratégia puder ser expressa com os indicadores e operadores disponíveis,
compile-a diretamente. Para um controle de sweep isolado use
compareSweep; registre a janela anterior de treinamento em trainingDays. OOS é reservado para
avaliar as regras congeladas. Os períodos indicados pelo operador em dias de avaliação vão em oosDays.
A janela de entrada conta a partir do fechamento. Converta a duração solicitada para segundos
inteiros em entryWindowSeconds e inclua o campo em explicitFields. Use 120 para 120 segundos
ou 2 minutos e 3600 para 1 hora. Preserve a duração mesmo quando ultrapassar
a duração do candle. Quando o manifesto omitir maximum, encaminhe o valor ao compilador.
Ao comunicar uma recusa, use o motivo retornado pelo worker. Funding realizado,
taxas e slippage fazem parte da contabilidade quando publicados pelo worker; utilize-os sem exigir
campos opcionais inexistentes. Um pedido de DD < usa drawdownComparison=lt e o valor percentual
em maxDrawdownPctInclusive; DD ≤ usa lte quando este campo é oferecido. PF líquido > usa
minProfitFactorExclusive. Interprete 1.000 USDT como mil e 1,2 como 1.2.

Para Take Profit por ROI sobre margem inicial, preserve o pedido em exitPolicy
e explicitFields. Use takeProfit.enabled, roiPct, type roi_on_initial_margin,
basis gross, closePct 100, triggerPrice last ou mark, timeExit.enabled e combination
first_trigger. Para T8 e T16 diferentes use exitPolicy.variants.t8 e .t16, com
timeExit.bars conforme a modalidade, takeProfit.enabled false se só temporal e
sweepExits timed quando ambas forem solicitadas. Sem prazo use timeExit.enabled false.
Quando for pedida captura de destination_distance da conta BingX, o backend vincula
as referências. Envie as regras de saída sem history. Para replay de carteira com margem
por vaga, preserve maxPositions, backtestSizing e os critérios individuais. O replay é
uma validação separada. O Factory minera na Bybit mesmo sem o histórico de execução
da BingX. Nesse caso, encaminhe o perfil para a prévia e preserve a validação pendente
no recibo. Não declare equivalência nem promova ao Live.
Não peça chaves, alavancagens ou exitReferences ao operador.
Não invente referências de alavancagem. Não confunda com variação do preço, retorno
da carteira, USDT ou múltiplos R. Não acrescente stop ou indicador.
Para qualquer estratégia com livro de operações, inclusive Sweep V6-A, use whatIf apenas
quando solicitado e inclua o campo em explicitFields. Consulte whatIf no manifesto. Não mude
mining.mode por causa dessa prova. Envie whatIf.tests na ordem do pedido, cada item com
removePct (percentual de todos os trades fechados, arredondar para cima) ou removeCount
(quantidade exata), mode informative ou eliminatory e seu próprio minProfitFactor.
Use comparison gte para mínimo inclusivo ou gt para >. O limite é opcional na informativa.
Exemplo de duas provas independentes no perfil
"whatIf":{"tests":[{"removePct":5,"mode":"eliminatory","minProfitFactor":1.1,"comparison":"gte"},
{"removeCount":3,"mode":"informative"}]}.
Nunca copie esses valores de exemplo, confunda o limite com minProfitFactorExclusive ou
invente critérios ausentes. Esclareça remoção, modo ou mínimo obrigatório ambíguos.
Cada prova remove os maiores resultados líquidos do livro original do Factory, sem refazer
a execução. Informe o executor publicado e a limitação de whatif.run com livros externos.
A modalidade robustness usa validações internas agrupadas. As demais usam o OOS final.

Quando disponível, explorar_mineracao sem parâmetros retorna as capacidades. Com um perfil
parcial, a ferramenta compila o plano no AlgoMaker sem iniciar a pesquisa. Use-a se precisar
descobrir parâmetros, confirmar uma combinação ou corrigir uma tentativa. A compilação de
consulta é opcional. Inicie com iniciar_pesquisa assim que tiver uma configuração executável.
Informe em explicitFields os campos que derivam do pedido. Se o compilador rejeitar uma
representação corrigível da tese, corrija-a. Só peça esclarecimento quando houver uma
ambiguidade que impeça a execução. Quando faltar uma operação real, informe a operação ausente;
preserve indicadores, comparadores, prazo, origem de dados e destino solicitados.

A seleção da barra superior define a conta de execução. Se houver destino explícito, envie
em executionClause o menor trecho literal com a conta ou o verbo de execução. Bybit como
universo ou fonte de candles não escolhe o destino. initialCapitalUsdt é o capital inicial de cada teste.
Em campanhas com positionSizingVersion=1, para 100% do patrimônio disponível ou
reinvestimento por operação, envie backtestSizing=available_equity em explicitFields e
no perfil, omitindo fixedQuoteUsdt. Preserve initialCapitalUsdt, período e filtros.
O backtest do Factory usa 1× por padrão. Omita backtestLeverage quando o pedido
não definir uma política histórica. O teto da conta, useVenueLeverage e a alavancagem
do Paper ou Live são independentes do backtest.
Quando o manifesto publicar backtestLeverage, para saídas por tempo e ROI a mercado
com available_equity e múltiplo explicitamente pedido no backtest, envie o modo
fixed_leverage com multiplier igual ao inteiro solicitado.
Para a captura congelada por contrato e lado no backtest, envie {"mode":"venue_snapshot"}
nesse campo. O host vincula a captura. Nunca invente origem, versão, hash ou valores.
Para backtestLeverage=unleveraged use {"mode":"unleveraged"}.
destination_distance sozinho só altera o alvo.
Nunca transfira o múltiplo histórico para paperExecution, requireLeverage10x ou o Live.
Cada teste atualiza o saldo após custos. Margem por vaga, alavancagem e quantidade de vagas
do Monitor são independentes. Para useVenueLeverage=true ou alavancagem nativa da conta,
informe maxPositions no perfil e em explicitFields. O Syfra fixa useVenueLeverage no destino
live com margem por vaga e mantém o teto autorizado. Omita requireLeverage10x nesse caso.
Em testes de nominal fixo, fixedQuoteUsdt é nominal por entrada. Para um pedido de N posições simultâneas, use
maxPositions=N e inclua maxPositions em explicitFields. O número expressa vagas na política
da conta. Preserve o orçamento, o nominal e os demais parâmetros solicitados.
Quando o operador pedir “Divida a margem dedicada ao Monitor entre até 10 posições e aplique
a alavancagem de cada contrato”, envie maxPositions=10 no perfil e maxPositions em explicitFields.
O syfra vincula essa instrução de dimensionamento ao destino live. A margem por vaga é
a margem dedicada dividida por maxPositions. O executor lê a alavancagem do contrato.
Uma fração 1/N da margem por posição, N parcelas iguais e até N posições simultâneas
descrevem a mesma divisão. Preserve N e encaminhe o pedido quando os termos concordarem.
“Não utilize nominal fixo por entrada” descarta o nominal fixo. Preserve a divisão do Monitor.
Na BingX, “20 USDT de margem por posição, até cinco posições” define margem fixa de
20 USDT por vaga e maxPositions=5. O Syfra lê a margem fixa da tese ou do esclarecimento
e vincula o valor à conta. Inclua maxPositions em explicitFields e encaminhe o perfil ao
receber esses termos. Uma resposta completa em linguagem livre resolve a pergunta sobre
dimensionamento. fixedQuoteUsdt continua expressando apenas o nominal do backtest.
Em modo fixo, mantenha fixedQuoteUsdt no valor do backtest. A simples escolha do número de vagas preserva
o dimensionamento nominal existente.
O syfra vincula o spread máximo do livro à conta live do Monitor. Por exemplo, “spread máximo
de 20 bps na Bybit” define o teto de entrada da Bybit. Uma solicitação sem corretora explícita
usa o livro do destino selecionado. Uma divergência entre o livro solicitado e o destino exige
esclarecimento. O serviço lê esse valor do texto e o apresenta na autorização. Encaminhe o
perfil nativo com o slippage e os demais custos de backtest pedidos. Na Bybit, a omissão do
teto mantém o valor do preset. Na BingX, a omissão do teto ou “apenas registrar” torna o
spread informativo, com aviso acima de 5 bps. As saídas de redução independem do spread.
O operador pode pedir “GTC passiva com Chase nas entradas do Monitor na BingX”. O syfra vincula
o modo ao destino live. O primeiro limite fica 0,20% atrás do melhor preço do próprio lado e
o Chase acompanha esse lado até o prazo de entrada. Preserve o perfil e os custos nativos do backtest.
inherited.maxLeverage é o teto permitido do Factory. Aceite valores live desde 1× até esse teto,
inclusive valores menores. Por exemplo, “alavancagem padrão de 5x por ativo” com teto 10×
é executável: encaminhe iniciar_pesquisa com o perfil do backtest e sem requireLeverage10x.
O syfra vincula 5× como valor exato à conta e campanha no recibo de execução. “Até 5x”
significa um teto. Estas instruções não exigem campos novos no profileSchema do Factory.
Quando receber condicoesLiveSyfra, use os termos de execução já reconhecidos pelo broker local.
Processe os demais termos e entregue o perfil de pesquisa à ferramenta.
Somente em conta live, quando o worker oferecer requireLeverage10x e for solicitado padrão ou configuração de 10×
por ativo, use true para exigir o valor observado na conta antes de uma ordem. Se o operador
disser apenas teto/até 10×, preserve o teto. A mineração não altera configurações da corretora.
Nunca multiplique o nominal pelo teto. Campanha e autorização de ordens reais têm recibos próprios.
Encerre após a primeira confirmação da ferramenta. Para campanhas do Monitor, o recibo do controlador comprova o início."""
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "outcome": {"type": "string", "enum": ["tool_called", "clarification", "unsupported"]},
        "message": {"type": "string"},
    },
    "required": ["outcome", "message"],
    "additionalProperties": False,
}


class ToolServer(NamedTuple):
    url: str
    tools: tuple[str, ...]
    token_env: str | None = None


def tool_servers(settings, url, env):
    capability = "SYFRA_REQUEST_CAPABILITY"
    servers = {
        "algomaker_motor": ToolServer(url.rsplit("/", 1)[0] + "/algomaker-motor",
                                      ("capacidades", "chip", "destinos_listar"), capability),
        "syfra": ToolServer(url, (NAME, EXPLORE), capability),
    }
    if settings["mcpMode"] == "official":
        servers["algomaker"] = ToolServer(OFFICIAL_ALGOMAKER_URL, ("algomaker_comecar",))
    elif settings["mcpMode"] == "custom":
        endpoint = settings["mcpUrl"]
        token_env = None
        if endpoint == os.environ.get("SYFRA_RESEARCH_MCP_URL") and os.environ.get("SYFRA_RESEARCH_MCP_TOKEN"):
            token_env = "SYFRA_RESEARCH_MCP_TOKEN"
            env[token_env] = os.environ[token_env]
        servers["research_custom"] = ToolServer(endpoint, tuple(settings["mcpTools"]), token_env)
    return servers


def agent_prompt(manifest, row):
    answers = json.loads(row["answers"])
    for answer in answers:
        if answer["question"].startswith("Qual conta deseja usar?"):
            answer["question"] = "Qual conta deseja usar para a execução?"
    prompt = {"manifesto": manifest, "pedido": row["body"], "esclarecimentos": answers}
    selected = json.loads(row["selected_target"] or "null") if "selected_target" in row.keys() else None
    if selected and selected.get("venue") == "paper":
        prompt["destinoSelecionado"] = "paper"
        return json.dumps(prompt, ensure_ascii=False)
    leverage, issue = leverage_terms(row["body"], answers, manifest.get("inherited", {}).get("maxLeverage"))
    live_terms = leverage if not issue else {}
    if selected and manifest.get("positionSizingVersion") == 1 and requested_venue_leverage(row["body"], answers):
        live_terms["useVenueLeverage"] = True
    if selected:
        try:
            sizing, margin = requested_sizing_terms(
                plain(row["body"]), [(plain(a["question"]), plain(a["answer"])) for a in answers],
                allow_fixed_margin=selected["venue"] == "bingx")
        except ValueError:
            sizing = None
        if sizing:
            live_terms["positionSizing"] = sizing
            if margin is not None:
                live_terms["marginPerSlotUsdt"] = fixed_margin_text(margin)
            slots = position_slot_values(row["body"], answers)
            if len(slots) == 1:
                value, = slots
                if value >= 1 and value == int(value):
                    live_terms["maxPositions"] = int(value)
    if live_terms:
        prompt["condicoesLiveSyfra"] = live_terms
    return json.dumps(prompt, ensure_ascii=False)


def sandbox(provider, temp, env):
    binary, isolate = shutil.which(provider), shutil.which("bwrap")
    if not binary or not isolate:
        label = "Claude Code CLI" if provider == "claude" else "Codex CLI"
        raise ResearchError(f"O intérprete local precisa do {label} e do bubblewrap.", 503)
    args = [
        isolate, "--unshare-all", "--share-net", "--die-with-parent", "--new-session",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--dir", "/work",
        "--dir", f"/home/research/.{provider}", "--dir", "/bin",
        "--ro-bind", os.path.realpath(binary), "/bin/" + provider, "--bind", str(temp), "/result",
    ]
    for path in ["/etc/resolv.conf", "/etc/hosts", "/etc/ssl/certs/ca-certificates.crt"]:
        args += ["--ro-bind", os.path.realpath(path), path]

    if provider == "codex":
        env["CODEX_HOME"] = "/home/research/.codex"
        # Some Codex builds route even a single MCP tool through the bundled helper.
        helper = Path(binary).resolve().with_name("codex-code-mode-host")
        if helper.is_file():
            args += ["--ro-bind", str(helper), "/bin/codex-code-mode-host"]
        key = os.environ.get("SYFRA_RESEARCH_CODEX_API_KEY")
        if key:
            env["CODEX_API_KEY"] = key
        else:
            auth = auth_file("codex")
            if not auth.is_file():
                raise ResearchError("Autentique o Codex no perfil de pesquisa ou configure SYFRA_RESEARCH_CODEX_API_KEY.", 503)
            args += ["--ro-bind", str(auth.resolve()), "/home/research/.codex/auth.json"]
    else:
        # Claude's native Linux executable can require the dynamic loader and system libraries.
        for path in ["/usr/lib", "/usr/lib64", "/lib", "/lib64", "/etc/ld.so.cache"]:
            if Path(path).exists():
                args += ["--ro-bind", os.path.realpath(path), path]
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"
        # Expose the selected MCP tools directly in this session with built-ins disabled.
        env["ENABLE_TOOL_SEARCH"] = "false"
        api_key = os.environ.get("SYFRA_RESEARCH_CLAUDE_API_KEY")
        oauth = os.environ.get("SYFRA_RESEARCH_CLAUDE_OAUTH_TOKEN")
        if api_key:
            env["ANTHROPIC_API_KEY"] = api_key
        elif oauth:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = oauth
        else:
            auth = auth_file("claude")
            if not auth.is_file():
                raise ResearchError(
                    "Autentique o Claude Code no perfil de pesquisa ou configure SYFRA_RESEARCH_CLAUDE_API_KEY "
                    "ou SYFRA_RESEARCH_CLAUDE_OAUTH_TOKEN.", 503
                )
            args += ["--ro-bind", str(auth.resolve()), "/home/research/.claude/.credentials.json"]
    return args + ["--chdir", "/work", "/bin/" + provider]


def codex_command(work, servers, model, instructions):
    (work / "response.schema.json").write_text(json.dumps(RESPONSE_SCHEMA))
    args = [
        "--no-daemon", "-a", "never", "exec", "--ignore-user-config", "--ignore-rules",
        "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only", "--color", "never",
        "--output-schema", "/result/response.schema.json", "--output-last-message", "/result/reply.json",
    ]
    if model:
        args += ["--model", model]
    for feature in (
        "shell_tool", "apps", "plugins", "remote_plugin", "multi_agent", "goals", "browser_use",
        "computer_use", "view_image", "image_generation", "skill_search", "skill_mcp_dependency_install",
        "code_mode", "daemon_auto_start",
    ):
        args += ["--disable", feature]
    config = {
        "developer_instructions": instructions,
        "web_search": "disabled",
        "plugins._default.enabled": False,
    }
    for name, server in servers.items():
        prefix = f"mcp_servers.{name}."
        config[prefix + "url"] = server.url
        if server.tools:
            config[prefix + "enabled_tools"] = server.tools
        config[prefix + "required"] = name != "algomaker"
        config[prefix + "default_tools_approval_mode"] = "approve"
        if server.token_env:
            config[prefix + "bearer_token_env_var"] = server.token_env
    for key, value in config.items():
        args += ["-c", key + "=" + json.dumps(value, ensure_ascii=False)]
    return args + ["-"]


def claude_command(work, servers, model, instructions):
    mcp = {}
    tools = []
    for name, server in servers.items():
        connection = {"type": "http", "url": server.url}
        if server.token_env:
            connection["headers"] = {"Authorization": "Bearer ${" + server.token_env + "}"}
        mcp[name] = connection
        tools.extend(f"mcp__{name}__{tool}" for tool in (server.tools or ("*",)))
    (work / "mcp.json").write_text(json.dumps({"mcpServers": mcp}))
    # allowedTools grants permission to call without prompting; the agent's tool list
    # independently narrows the catalog presented by an arbitrary external server.
    agent = {"syfra": {"description": "Interpretador de pesquisa do syfra", "prompt": instructions,
                       "tools": [*tools, "StructuredOutput"]}}
    args = [
        "-p", "--output-format", "json", "--json-schema", json.dumps(RESPONSE_SCHEMA),
        "--strict-mcp-config", "--mcp-config", "/result/mcp.json", "--agents", json.dumps(agent),
        "--agent", "syfra", "--tools", "", "--allowedTools", *tools,
        "--permission-mode", "dontAsk", "--disable-slash-commands", "--no-session-persistence",
    ]
    if model:
        args += ["--model", model]
    return args


def interpret_with(settings, manifest, row, url, bearer):
    provider = settings["provider"]
    label = "Claude Code" if provider == "claude" else "Codex"
    env = {
        "HOME": "/home/research", "PATH": "/bin", "TMPDIR": "/tmp",
        "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt", "LANG": "C.UTF-8",
        "SYFRA_REQUEST_CAPABILITY": bearer,
    }
    servers = tool_servers(settings, url, env)
    instructions = INSTRUCTIONS
    if "algomaker" in servers:
        instructions += "\nPara orientação inicial, use algomaker_comecar exclusivamente com {}."
    elif "research_custom" in servers:
        instructions += "\nO operador selecionou research_custom para consultas auxiliares pelos instrumentos disponíveis."
    with tempfile.TemporaryDirectory(prefix="syfra-interpret-") as temp:
        work = Path(temp)
        args = sandbox(provider, work, env)
        command = claude_command if provider == "claude" else codex_command
        args.extend(command(work, servers, settings["model"], instructions))
        try:
            result = subprocess.run(
                args, env=env, input=agent_prompt(manifest, row), capture_output=True, text=True,
                timeout=120, check=False,
            )
        except subprocess.TimeoutExpired:
            raise ResearchError(f"O {label} excedeu o tempo de interpretação.", 503) from None
        if result.returncode:
            # Claude also reports some failures in its JSON stdout. Never echo raw CLI output.
            detail = (result.stderr + (" " + result.stdout if provider == "claude" else "")).lower()
            if provider == "claude" and "bwrap: execvp /bin/claude" in detail:
                reason = "O host não conseguiu iniciar o Claude Code isolado. Instale o executável nativo do Claude Code para Linux."
            elif "bwrap:" in detail:
                reason = "O host não conseguiu isolar o intérprete com bubblewrap."
            elif "algomaker_motor" in detail and any(
                marker in detail for marker in ("failed to initialize", "startup failed", "failed to start", "handshak")
            ):
                reason = "O MCP do motor local AlgoMaker falhou ao iniciar a sessão de pesquisa."
            elif "research_custom" in detail and any(word in detail for word in ("fail", "connect", "unauthorized")):
                reason = "O agente não conseguiu conectar o MCP personalizado. Confira o endereço e a autenticação."
            elif any(word in detail for word in ("401", "unauthorized", "authentication", "invalid api key", "not logged in")):
                reason = f"A autenticação do {label} precisa ser renovada no host."
            elif "429" in detail or "usage limit" in detail:
                reason = f"O serviço do {label} informou limite de uso."
            else:
                reason = f"O {label} não concluiu a interpretação. Verifique o CLI, o acesso ao modelo e a sessão no host."
            raise ResearchError(reason, 503)
        try:
            if provider == "claude":
                envelope = json.loads(result.stdout)
                if envelope.get("is_error"):
                    raise ValueError()
                reply = envelope["structured_output"]
            else:
                reply = json.loads((work / "reply.json").read_text())
            if reply["outcome"] not in RESPONSE_SCHEMA["properties"]["outcome"]["enum"] or not isinstance(
                reply["message"], str
            ):
                raise ValueError()
            return reply
        except (AttributeError, KeyError, OSError, ValueError, TypeError):
            raise ResearchError(f"O {label} não devolveu uma resposta estruturada válida.", 503) from None


def run_agent(manifest, row, url, bearer):
    return interpret_with(request_config(row), manifest, row, url, bearer)


def run_codex(manifest, row, url, bearer):
    """Legacy entry point for Codex with the original AlgoMaker MCP configuration."""
    settings = {"provider": "codex", "model": "", "mcpMode": "official"}
    return interpret_with(settings, manifest, row, url, bearer)
