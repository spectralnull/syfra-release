# Workspace 5:system

[Documentação](../README.md#operação) · Operação

[Painéis](#uso) · [Capital](#movimentações-de-capital-na-bingx) · [Fontes](#integração-e-fontes) · [Validação](#validação) · [Observe e OMEX](#observação-automática-e-contexto-omex)

Implementação e validação em 13 de dezembro de 2026.

## Uso

Abra o workspace com **Alt+5**. O mosaico inicial tem Financial e Risk em cima e Strategy e Market embaixo. Em **Strategy → Ranking**, pesquise por nome, ID, contrato ou campanha, marque as estratégias e use **VIEW CHART**. O launcher também reabre a janela com `open strategy-chart`.

O gráfico mostra um contrato por vez. Use a roda para ajustar o zoom e arraste para navegar. Selecione uma linha para centralizar a execução. Os botões IN e OUT do detalhe permitem rever as duas extremidades. Clique em um grupo de marcadores para ver horários, preços, quantidade, taxas e resultados individuais. O gráfico mantém as estratégias dos outros contratos selecionadas. A legenda oculta séries e o botão × remove a seleção também do Ranking.

O período histórico é compartilhado e começa em 30 dias. Os filtros de operações são compartilhados entre Trading History, Quality e Attribution. A seleção do Ranking afeta apenas o Strategy Chart. Para reconciliar os resultados, reproduza em Trading History o contrato, a população de estratégias e o período visíveis no gráfico. Selecione uma única estratégia para conferir sua linha separadamente. A curva de PnL e os totais usam os encerramentos do período, independentemente do zoom. A curva para na primeira lacuna de PnL líquido.

Em **Risk → Exposure**, *Wallet equity* corresponde ao NET da Wallet em Live. *Gross exposure* soma os valores nocionais das posições. *Net exposure* subtrai o nocional vendido do comprado. Uma única posição short gera exposição líquida negativa mesmo quando a posição está dando lucro. Em Live, o nocional usa a quantidade absoluta multiplicada pelo preço de marcação. *Account leverage* divide a exposição bruta pelo patrimônio da conta. *Initial margin* soma a margem inicial informada pela exchange para as posições abertas.

## Movimentações de capital na BingX

Na topbar, selecione Live, BingX mainnet e a conta desejada. Em **Financial → Capital & Costs → Capital movements**, confira a cobertura de cada fonte e os últimos 500 lançamentos confirmados do período, em USDT. O total considera o período inteiro até o horário exibido em *Through UTC*. Cobertura parcial, erro ou atraso superior a três minutos no relógio do painel deixam o total indisponível. Os horários do evento e da primeira coleta são distintos.

- **USDT-M transfers** usa o [extrato de perpétuos](https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-account/api-reference.md) filtrado por `TRANSFER`. O sinal determina a entrada ou saída. A origem na conta principal ou em outra subconta pode ser desconhecida. O histórico não altera PnL, ordens, autorizações ou orçamento.
- **Wallet deposits** e **Wallet withdrawals** usam os [históricos da carteira](https://github.com/BingX-API/api-ai-skills/blob/main/skills/spot-wallet/api-reference.md), estado 6, valor informado e sentido do movimento. Usamos a criação do depósito e o pedido do saque. Interpretamos datas sem fuso como UTC. O total de saques mostra o valor informado, sem inferir débito adicional de tarifa. Uma entrada na carteira seguida de transferência para futuros só entra uma vez no cálculo de futuros.
- **Financial → Equity History** e **Risk → Drawdown** mostram patrimônio nominal e ajuste por cotas nos extremos amostrados. A série começa na primeira amostra conciliada disponível. Há um ponto por intervalo de 15 minutos, mais as extremidades. O máximo observado pode perder oscilações intraperíodo. Para avaliar um fluxo, exigimos amostras adjacentes sem posição e sem PnL aberto, separadas por até dois minutos, saldo exato, nenhuma execução ou funding registrado entre as duas e um único horário de transferência. Fluxos simultâneos são agrupados. Sem evidência suficiente, o ajuste fica N/A. Os lançamentos continuam visíveis. As séries do Observe baseadas em extratos revisados permanecem separadas. Histórico de transferências anterior à primeira amostra não reconstrói o patrimônio daquela época.

O executor compartilhado inicia a coleta em segundo plano na próxima inicialização da versão atualizada. O controle geral do executor governa a tarefa. Uma instância já em execução continua com o código anterior. A cada rodada, o cliente de leitura valida o UID, consulta os sete dias mais recentes e espera 60 segundos após todas as contas. A cada cinco minutos por fonte, revisita uma semana anterior até 84 dias e repete o ciclo. Há divisão por tempo nas páginas de mil registros e limite de 31 consultas de página por janela. Entradas conflitantes ou ausentes na revisão bloqueiam a confirmação do intervalo. Falhas de permissões são locais à fonte. Nenhuma permissão de movimentação é necessária ao código. Paper, VST e Bybit ficam fora deste coletor.

A base privada `capital/<escopo>.sqlite3` fica no diretório Live de cada instalação. O escopo inclui venue, ambiente, ID local e hash do UID. A aplicação reaproveita o contrato `shadow.flow.v1`, a verificação de fatos e o índice de cotas. O inventário local do AlgoMaker 0.0.219 não expõe um conector desse extrato. Para reproduzir offline, rode `python3 -B -m unittest -v execution.tests.test_capital` e o teste do navegador descrito abaixo. A simulação usa o relógio inicial 1800000000000 ms UTC e transporte em memória. Verifique que 100 USDT, perda de 5 e entrada de 100 produzem patrimônio de 195 e retorno ajustado de −5%.

Após integração autorizada, compare os primeiros lançamentos com o extrato da conta, verifique a cobertura diária e investigue atrasos, divergências e números indisponíveis antes de usar o ajuste. Não amplie permissões para contornar lacunas. Para reverter, restaure a versão anterior do código na próxima manutenção autorizada e preserve as bases de capital, Observe e execução com seus arquivos WAL, ordens e proteções. Não interrompa a gestão de posições para validar a coleta.

## Integração e fontes

| Janela | Leituras | Critério |
| --- | --- | --- |
| Financial | Monitor, carteira selecionada, projeção Wallet, fills e funding | Patrimônio Paper menos capital inicial. Em Live, Venue PnL soma o realizado informado pela corretora ao aberto somente quando ambos existem. O período do realizado depende do campo da corretora. A aba Trading History separa os contratos da mesma estratégia. Caixa por lançamento e operações por encerramento permanecem separados. |
| Risk | Projeção Positions, posições líquidas da exchange, alocação, política, proteções e série de equity | Cada posição líquida entra uma vez no total. Lotes lógicos têm tabela própria. O nível planejado não comprova a presença de uma ordem de proteção. |
| Strategy | Trades reconciliados e registros aprovados da Factory, inclusive campanhas arquivadas | Identidade por campanha, variante e instrumento. A referência fora da amostra é identificada à parte. A diferença exige o mesmo intervalo e número de trades. |
| Market | Candles LAST fechados, funding e open interest públicos da fonte selecionada | Universo de contratos do histórico, posições e referências compatíveis, mais BTC. Indicadores de 1 dia usam apenas a sequência contínua até o último fechamento UTC. Enquanto a janela está ativa, novas tentativas a cada cinco minutos consultam somente os contratos sem fechamento atual, fora de replay. |
| Strategy Chart | Fills confirmados, entradas e reduções do ledger, candles do Monitor e dados públicos do mercado ativo | Lotes Live por ID de entrada e ordens vinculadas. Em Paper, chave primária de abertura ou identificador explícito de evento, solicitação ou recibo. Fills sem vínculo verificável ficam fora dos marcadores. |

O dia civil usa o fuso do navegador. As tabelas e o eixo de tempo informam UTC. A janela móvel usa as 24 horas anteriores à leitura. Os retornos diários de risco usam a última observação disponível de cada dia UTC encerrado e exigem dias consecutivos. A anualização usa 365 dias e taxa de referência zero. VaR e CVaR históricos a 95% usam horizonte de um dia e pelo menos 20 retornos. Esses cálculos são descritivos e não alteram nenhuma política.

## Arquivos

- `src/shell/App.tsx` e `src/shell/catalog.ts` conectam o workspace à navegação, seleção global, launcher e projeções compartilhadas. O módulo visual é carregado sob demanda.
- `src/system/layout.ts` e `SystemWindows.tsx` integram o gerenciador nativo, os modos de janela e as 15 abas. Uma mudança de escopo, carteira, vínculo de conta ou campanha descarta a instância anterior.
- `src/system/Account.tsx`, `Strategy.tsx`, `Market.tsx`, `Chart.tsx`, `Price.tsx`, `analytics.ts`, `ui.tsx` e `system.css` implementam visualização, métricas e interação.
- `src/system/model.ts`, `data.ts`, `server.ts`, `src/strategies/data/bridge.ts` e `portfolio.ts` tratam contratos, cancelamento, escopo, relógio e caches. A rota GET é `/api/strategies/system`. O gateway macOS continua limitado a Paper.
- `execution/system_view.py`, `execution/position_view.py` e `execution/system_market.py` leem o SQLite em modo somente leitura e usam o transporte público configurado. Os consumidores existentes mantêm os limites originais de histórico.
- `src/system/system.test.ts`, `execution/tests/test_system_view.py` e `tests/system.browser.mjs` cobrem cálculos, projeções, isolamento e navegador. O comando `npm test` separa a suíte Vitest de `src` da suíte Node do gateway e evita artefatos locais em `.playwright`.

## Validação

| Verificação | Resultado |
| --- | --- |
| Build e typecheck | Passaram. Módulo System com 43,13 kB de JavaScript, 16,75 kB gzip. O Vite ainda avisa sobre o pacote principal de 572,20 kB. |
| Vitest e Node | 336 testes em 54 arquivos e 6 do gateway passaram. |
| Python | 482 de execução, 173 de pesquisa, 33 de diagnóstico e 4 de inicialização passaram. |
| Verificação estática | Ruff nos arquivos Python da alteração e `git diff --check` passaram. O projeto não tem script de lint para TypeScript. |
| Navegador | Chrome headless, build de produção com respostas interceptadas. As 15 abas, TILE, FLOAT, FOCUS, paginação, grupos de fills, remoção e inclusão, dois ativos, mudança de conta, resposta atrasada, recuperação após HTTP 503 e largura de 390 px foram exercitados. |
| Leituras reais | A ponte retornou HTTP 200 nas leituras locais de Paper, Bybit e duas contas BingX. As consultas públicas a BTC retornaram 130 candles de 15 min e 400 diários por exchange. Houve uma falha intermitente de mercado na BingX em uma tentativa anterior. O GET específico de OI respondeu. |

No recorte local de todo o histórico, havia 11 trades Paper, 7 Bybit e 2 em uma das contas BingX. A outra estava sem trades. Havia 6 fills Paper e 40 BingX sem vínculo confirmado. Foram encontrados registros da Factory para 11 trades Paper e 6 Bybit. A presença de uma referência não garante amostras comparáveis. Resultados de backtests Bybit não foram usados como desempenho BingX.

## Medição do gráfico

O teste usou 10.000 trades, 30.000 fills, quatro estratégias e dois contratos em 1440 × 950. No contrato visível, 7.500 trades produziram 2.500 USDT líquidos tanto no gráfico quanto em Trading History. Os dados são fixtures isoladas do navegador.

| Medida | Resultado observado |
| --- | --- |
| Clique em VIEW CHART até o primeiro desenho com dados | 63,7 ms |
| 90 eventos de zoom sincronizados com quadros | 61,0 quadros/s na amostra, intervalo p95 de 16,9 ms |
| Canvas parado por 5,5 s | 0 redesenhos |
| Heap JS após coleta, antes e depois de dez ciclos completos | 7.446.080 → 7.631.204 bytes, diferença de 185.124 bytes |

Para reproduzir, execute `npm run build` e `npm run test:system-browser` com Playwright disponível. As variáveis opcionais `PLAYWRIGHT_MODULE` e `CHROME_PATH` indicam o módulo e o executável instalados fora do projeto. O teste intercepta as requisições e grava as capturas em `.playwright/system-check/`.

Os tempos medem a interface com o resumo já carregado, sem latência externa nem processamento de um ledger real desse tamanho. A medição de heap não inclui GPU, processo Python ou memória total do navegador. O repouso do canvas não interrompe as leituras compartilhadas. O servidor ainda reconcilia os lotes do período e indexa os eventos antes de paginá-los. O cliente recebe o resumo dos trades e busca os fills em páginas de 512 no intervalo visível com margem de 15%. O teste não estabelece um limite superior de consumo nem exclui vazamentos de longa duração.

## Lacunas

- Paper fornece histórico de equity e capital inicial. Parte das saídas tem horário em segundos sem ID que permita ligá-las ao fill exato. Não há aproximação temporal. O replay de pesquisa não é uma carteira simulada. O leitor aceita relógio Paper explícito e restringe os candles aos registros já recebidos nesse modo. Não havia replay operacional ativo para validar de ponta a ponta.
- Em Live, a série e o extrato automáticos dependem do coletor compatível e da cobertura por fonte. Retorno ajustado, giro sobre principal e métricas que dependem dessa série ficam indisponíveis nesse caso. Funding por contrato não é rateado entre estratégias. Quando o histórico de liquidações é insuficiente, o resultado líquido permanece indisponível.
- O motor instalado não fornece faixas p5–p95, tolerâncias de aderência, todos os dados de risco inicial, MAE/MFE ou cotações de decisão por trade. Também não expõe a metodologia completa ou saídas calibradas de viés, exaustão e validação de reversões. Os campos mostram N/A e o motivo. As abas apresentam os componentes observáveis, sem estimar os scores ausentes.
- As trocas da topbar e a recuperação foram testadas com respostas controladas. A leitura de dados reais foi separada desses testes. Não foram abertas conexões privadas novas, alteradas configurações de conta ou enviadas ordens reais.

## Observação automática e contexto OMEX

Ao enviar uma pesquisa, o diário registra o horário e informa o padrão Observe. A solicitação não precisa mencionar Health. O vínculo no painel exige recibo aceito, campanha e destino conferidos, inclusive a identidade da conta quando Live. Pedidos antigos continuam legíveis. A avaliação usa o contrato de membros aprovados do Monitor. O estudo de clusters e os relatórios de importação com contabilidade própria continuam independentes.

Com `SYFRA_OMEX_URL` apontando para o encaminhamento HTTP local, o servidor do painel atualiza o contexto mesmo com a janela fechada. A cada rodada, separada por 15 segundos de repouso, considera a união dos aprovados de Bybit Linear em cada raiz de campanha e BTC. Atualiza o catálogo a cada seis horas e até três séries pendentes em sequência. A prioridade é da série com o corte mais antigo. A cobertura de carteiras grandes pode levar várias rodadas. Uma falha impõe espera de um minuto ao transporte e cinco minutos ao item. Desligar o conjunto suspende as consultas automáticas. A próxima rodada consulta o estado do controle geral antes de iniciar.

A lista de GETs sob `/v1/terminal/market` contém somente `instruments`, `ohlcv` e `funding-history`. O contexto é da Bybit mainnet, perpétuos USDT, com mercado, ativo, intervalo e origem fixados pelo servidor. O catálogo não garante histórico completo. O cache em `system-context/` na raiz de estado conserva dados públicos e o momento de leitura, com atualização incremental, sobreposição do último intervalo e um escritor por origem. Ele pode receber revisões. Não substitui a fita de evidências disponível na decisão. O histórico diário usa 400 barras fechadas, o funding realizado cobre uma janela móvel de 24 horas até a hora UTC encerrada. O painel mostra a última taxa como percentual por evento. Uma taxa indisponível permanece N/A.

Abra **Market → Signal Context** para verificar cobertura, fechamento, retorno de 30 dias, correlação com BTC e funding. O Chart filtra o contexto pelos membros visíveis do contrato selecionado. Símbolos de origem sem contrato de execução mapeado na BingX ficam fora da cobertura do destino e recebem aviso. Para o gráfico e os indicadores da Bybit mainnet, o sistema prioriza barras gravadas do Monitor quando disponíveis em Paper, consulta as lacunas no cache ou histórico do túnel e conserva o acesso público direto como contingência. O replay Paper usa somente a gravação local. Para BingX e Bybit testnet, candles de execução permanecem na exchange e ambiente selecionados. A referência pública do sinal aparece separada. Os lançamentos da carteira e as profundidades das ordens seguem o destino. Dados do OMEX não alteram sinais, admissão, saídas, seleção ou taxas da conta.

Reproduza com `python3 -B -m unittest execution.tests.test_system_cycle`, `npm run validate -- plan --base HEAD` e `npm run validate:matrix`. Verifique a troca de carteira, a ausência de dados futuros no replay e a continuidade sem túnel. Acompanhe lacunas, idade dos cortes e consumo de disco. Para retirar a fonte externa, omita a variável na próxima carga autorizada do painel. Preserve os bancos e o histórico. Consulte [Health P1](../validacao/strategy-health-p1.md) para os limites da simulação e a reversão do observador.
