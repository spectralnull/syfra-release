# Composição de estratégias pelo catálogo do AlgoMaker

[Documentação](../README.md#referência) · Referência

Em `/pesquisa`, selecione a carteira Paper e descreva a regra desejada. A lista de exemplos contém **Catálogo AlgoMaker · Supertrend**. A IA pode consultar o catálogo e compor novas regras com os operadores disponíveis. O Factory aceita uma declaração de dados e compila o modelo. O operador confere a estratégia, a carteira, a política de saída, a grade, o orçamento e os limites antes de responder `confirmo`.

## Exemplo do editor

```text
Execute Full Mining com uma estratégia independente do catálogo nativo do AlgoMaker. Teste BTCUSDT da Bybit Linear em candles LAST fechados de 15m, somente em Paper.
Use Supertrend com período 10 e pesquise multiplicadores de 2 a 3 com passo 0,5. Entre LONG quando a saída dir cruzar acima de zero e SHORT quando cruzar abaixo de zero. Use Stop and Reverse a mercado, sem piramidagem.
Use uma janela móvel com 384 barras anteriores à decisão. Treino inicial de 30 dias, três validações de 10 dias e últimos 30 dias UTC completos para o teste final. Use 100 USDT por teste, 1×, reinvestimento e dois workers. Mostre a grade, os custos e os critérios antes de iniciar.
```

Na prévia de teste a IA foi simulada, com chamada ao MCP local em memória, gramática e compilador reais. O modelo apresentou três multiplicadores (2, 2,5 e 3), nove treinos, nove validações, 27 estresses e até uma avaliação final. A campanha desse exemplo parou na prévia. As campanhas com mercado simulado usam parâmetros menores para exercitar a aprovação e as falhas. A tradução livre por um agente externo e a operação contínua ainda precisam ser observadas.

## Como o contrato funciona

1. O manifesto do worker publica `nativeComposition`. A ferramenta `explorar_mineracao` com `grammar=true` retorna operadores e códigos do registro instalado. Com `codes`, retorna tipos, limites, padrões e saídas. Uma nova combinação representável nessa gramática dispensa alterações no Factory e no Monitor.
2. O intérprete envia `algomaker.native@1.0.0`, a versão do contrato, com `nativeStrategy.indicators` e predicados. A consulta com `profile` verifica a compilação sem iniciar uma pesquisa. A versão atual aceita indicadores internos do motor, séries OHLCV, campos de tempo, aritmética, comparações, cruzamentos e combinações booleanas. Só aceita dados estruturados. Referências desconhecidas, campos excedentes, indicadores não usados e deslocamentos futuros são recusados.
3. Os valores fixos ficam em `params`. A grade de `strategyParameters` usa chaves como `st.mult` com número, lista ou faixa inclusiva com passo e extras. O compilador aplica os padrões publicados aos campos omitidos. Um parâmetro fixo e pesquisável ao mesmo tempo é ambíguo. Os limites atuais são 16 declarações, 32 eixos e 2.000 configurações por contrato. A lista de eixos pode ser vazia. O recibo registra o perfil, as versões, as fontes e o hash do modelo.
4. `stop_and_reverse` exige `entry_long` e `entry_short`. Após fechar a posição oposta, a nova entrada passa pela admissão. `signal_exit` exige uma saída correspondente a cada lado declarado, por exemplo `entry_long` e `exit_long`. Permite apenas LONG, apenas SHORT ou ambos. A saída encerra a posição sem reentrada na mesma barra. Entradas simultâneas conflitantes tornam a avaliação indisponível.
5. O motor calcula `compute_indicators` e `evaluate` em uma janela móvel de barras anteriores (384 por padrão, configurável de 2 a 10.000) mais o candle fechado de decisão. Indicadores recursivos dependem da extensão da janela. O histórico e o Monitor usam a mesma convenção, sem alimentar o motor com candles futuros. O compilador valida a declaração de cada configuração e exercita os extremos da grade em dados artificiais. Disponibilidade na série real é verificada durante a avaliação. Falta de histórico ou saída não finita produz indisponibilidade.
6. A [mineração compartilhada](mineracao-occ.md) conserva as quatro modalidades, o congelamento por contrato antes do teste final, os custos, o cache, o limite de CPU e as evidências. Só Full Mining admite elegibilidade Paper. Uma configuração fixa em Full Mining também passa por formação e OOS, com a busca de alternativas e a vizinhança fora do plano. Os critérios são configuráveis para cada hipótese. O painel distingue execução de sinais, validação no Factory e diagnóstico Monte Carlo aditivo do AlgoMaker.

O adaptador atual usa Bybit Linear USDT, LAST 15m, MARK, funding e carteira Paper a mercado a 1×, sem piramidagem. O histórico processa cada sinal na abertura seguinte. O Monitor confere a seleção congelada, a definição, as fontes e o cursor. A gestão de vagas e a expiração continuam independentes do capital por backtest. O contrato não oferece execução Live, scripts arbitrários, indicadores personalizados carregados pelo usuário, múltiplos timeframes ou ordens de proteção intrabar. Uma necessidade nova de dados ou execução requer ampliar e testar o contrato correspondente. Estratégias já integradas preservam os próprios contratos, inclusive Sweep com confirmações técnicas.

A avaliação por janela fechada privilegia causalidade e pode ser custosa em grades grandes. A prévia informa o limite de avaliações por contrato. As contagens de sinais do relatório representam séries calculadas ou recuperadas, não chamadas individuais por candle. Não foi medido o tempo para o universo completo.

## Reavaliar um pedido Paper recusado

Na revisão `e5227f5`, uma proibição explícita como “Não utilize contas Live e não envie ordens reais” podia gerar **Regra sem suporte**. Se a seleção original é a carteira Paper desejada, abra **Reavaliar pedido** no mesmo recibo. O Syfra preserva o texto e o identificador, inicia uma nova interpretação e pede confirmação da prévia. Uma solicitação afirmativa de Live continua incompatível com a composição Paper.

O teste `Composition.test_retry_paper_only_grid_reaches_confirmation_without_dispatch` reproduz a reavaliação com o worker `cee9e02`, relógio simulado e carteira temporária. Confira 26 períodos × 7 multiplicadores, 1.000 simulações por configuração e 27 parcelas iguais. A abertura de uma posição na direção oposta descreve a reversão. O limite global continua em 27 vagas. A Bybit Linear fornece os candles e o destino continua Paper. Qualquer desvio na grade, no orçamento ou no destino exige rever o pedido antes de confirmar.

A correção está no intérprete e nas verificações do Syfra. Para reverter, restaure esses módulos em conjunto na versão anterior e preserve o diário de pedidos, as campanhas e as carteiras. O recibo anterior continua disponível até a reavaliação.

## Evidência local de 13/12/2026

Referências ao término do trabalho em Syfra `2eba225`, zustmme `021891c` e QuantInsight `6ea3463`, com alterações locais. A referência de instalação anterior à composição é o relatório `a2060332fff2fb6fd7c4b0086edb5dadcc595611479dc9767873ba8faeb46af2`. O Python do AlgoMaker 0.0.219 processou **57 indicadores e 82 saídas** do catálogo em uma série sintética com os parâmetros padrão. O ensaio cobre compilação e avaliação com esse conjunto de entradas. A compatibilidade de cada regra e combinação de parâmetros deve continuar sendo verificada.

- Na integração simulada, o Supertrend em grade de dois períodos e dois multiplicadores selecionou período 3 e multiplicador 1,5. Houve cinco execuções Paper simuladas. EMA e RSI em conjunto, com regra de saída e apenas LONG, geraram três execuções simuladas. Reabrir o Monitor na mesma barra preservou as contagens. Os limites permissivos desses testes exercitam caminhos de código.
- O [perfil histórico reduzido](../exemplos/composicao-supertrend.json) e o [recibo importável em Evidências](../validacao/evidencias/composicao-replay.json) usam BTCUSDT arquivado, período 10 e multiplicadores 2 e 3, em um replay offline com motor real. Formação de 08/12 a 12/12/2026 UTC, fim exclusivo. Dois dias de treino e duas validações de um dia. Foram quatro treinos, quatro validações, doze estresses e 400 simulações de cada método. Ambas as candidatas tiveram só uma janela positiva. A primeira encerrou quatro operações e a segunda uma. Exigiam-se duas janelas positivas e três operações ao todo. Não houve vencedora. O trecho de 12/12 a 14/12 UTC ficou fora do cálculo de desempenho. O arquivo contém a verificação posterior do calendário de funding.
- O replay da OCC com o modelo anterior reproduziu o recibo original byte a byte. A lista de equivalências é restrita aos hashes anteriores conhecidos da OCC. Não concede compatibilidade a estratégias compostas ou arquivos alterados arbitrariamente.

O ensaio é histórico exploratório e não estima a rentabilidade da tese. Os arquivos públicos são reconciliados e não reconstituem a disponibilidade de todo o catálogo em cada instante. Não há autorização de operação.

## Reprodução, regressão e reversão

> Para uma nova execução, [confirme a origem do QuantInsight Lite](../validacao/validacao-continua.md#confirmar-a-origem-do-quantinsight-lite). Os resultados registrados abaixo pertencem ao ambiente original. Uma troca de motor ou revisão pode alterar os hashes. Confira a proveniência antes de comparar os resultados.

Execute na raiz do Syfra com as dependências locais indicadas no [guia de mineração](mineracao-occ.md).

```sh
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
mkdir -p .state/composition
npm run validate -- plan --base HEAD
npm run typecheck
npm test
npm run validate:matrix
python3 -B packaging/macos/build_zip.py --output .state/composition/candidate.zip
python3 -B packaging/macos/build_zip.py --verify .state/composition/candidate.zip
python3 -B -m validation run --fresh --base HEAD --archive .state/composition/candidate.zip --reference-report a2060332fff2fb6fd7c4b0086edb5dadcc595611479dc9767873ba8faeb46af2
export W="$(realpath ../zustmme)" E="$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python" X="$HOME/Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages"
export SYFRA_STRATEGY_RUNTIME_DIR="$W" ALGOMAKER_PYTHON="$E" QI_EXTRA_PACKAGES="$X" PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export PYTHONPATH="$QUANTINSIGHT_ROOT/src:$PWD:$W/factory:$W:$X"
export WARCH="$(realpath ../zustmme/.state/account-runtimes/paper/campaigns/bybit-6e71a01ef70b909d-open_close_cross_ema_15m-v1.0.0-p69abd183e399e5ae3c2969d0)"
export TMPDIR="$PWD/.state/composition"
"$E" -B -m unittest research.tests.test_composition
"$E" -B -m validation.occ_replay "$WARCH" --composition docs/exemplos/composicao-supertrend.json > .state/composition/replay.json
cmp docs/validacao/evidencias/composicao-replay.json .state/composition/replay.json
```

A verificação `native-composition` do registro comum executa os testes de catálogo e os dois percursos completos simulados. Caminhos ou binários diferentes alteram a proveniência. Compare versões e configuração antes dos resultados. A verificação global pode sair com código 2 por falta de replays pareados ou de observações externas.

Para disponibilizar a mudança, carregue as versões correspondentes do painel, gateway, intérprete, controlador, Factory e Monitor Paper em uma janela autorizada. Confira `composition_protocol=1` no controlador e no Monitor. O serviço ativo incompatível impede a admissão. A composição usa os controles gerais existentes. Nenhum serviço foi reiniciado na entrega.

Observe na primeira campanha os indicadores e predicados efetivos, janelas, saídas, configuração congelada, custo por perna, latência e reapresentação de sinais. Divergência de hash, admissão sem seleção ou entrada após uma saída simples exige interromper novas admissões e reconciliar o estado. Para reverter, preserve arquivos da campanha, livros, recibos, ordens, proteções e cursores. Mantenha um Monitor compatível até resolver as posições de estratégias compostas. Depois restaure em conjunto as versões anteriores do Syfra e do worker. O controle geral pode interromper a gestão local de posições.
