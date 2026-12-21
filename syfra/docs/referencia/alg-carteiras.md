# Carteiras AlgoMaker no Syfra

[Documentação](../README.md#referência) · Referência

[Campanha salva](#iniciar-uma-campanha-salva) · [Importação](#preparar-uma-nova-importação) · [Monitor](#persistência-e-monitor) · [Aceite](#estado-de-aceite) · [Reprodução](#reprodução)

## Iniciar uma campanha salva

Selecione a carteira em **Paper**. Em **/pesquisa → Campanhas salvas → Campanhas do syfra**, escolha a campanha, confira o destino e o saldo e use **Iniciar campanha selecionada**. A consulta não inicia serviços. O Monitor usa o livro da carteira escolhida e o Factory reutiliza o teste aprovado. O capital de referência e o capital histórico pertencem ao teste. O modo original mantém os lotes e o proporcional usa o saldo na inscrição em relação à referência.

Um recibo integralmente aprovado é listado de forma automática. O início verifica a revisão, o motor, a seleção e as pendências da carteira antes de publicar o resultado do Factory. Uma troca de carteira exige atualizar a lista. Operações em aberto, admissões pendentes e funding ainda por reconciliar impedem a substituição. A revisão é restrita ao destino Paper. A autorização de Live permanece independente.

## Preparar uma nova importação

Em **Research → Campanhas salvas → Databank · .alg**, escolha um banco, importe o arquivo e confira a quantidade de membros e o SHA-256. Também é possível selecionar um registro existente. Abra **Criar campanha · regras originais**, informe a janela, o número de workers e o capital do teste. Escolha **Original** ou **Proporcional**. Para um segundo livro independente, informe o capital do Shadow. Em **Verificar compatibilidade**, confira as regras, a fonte de preços, os custos, o lote, a margem estimada e as incompatibilidades por setup.

**Backtest** exige confirmação. A revisão conserva as ocorrências na ordem de origem. Se precisar excluir um setup, marque a ocorrência na lista, crie outra revisão com a mesma base e repita o teste. Não há nova busca, redistribuição das parcelas excluídas ou limiar universal de aprovação. PF mínimo e `whatIf` são opcionais e incidem sobre fechamentos líquidos da simulação. O campo JSON aceita, por exemplo, `{"tests":[{"removeCount":1,"mode":"informative"}]}`. A revisão integral permanece disponível.

No **/pesquisa**, use o nome do registro com a palavra Databank, um nome de arquivo .alg ou os identificadores. A interpretação local dessa modalidade exibe a mesma prévia sem passar a tese a um executor Live. O formulário é o caminho para custos já registrados, janelas UTC explícitas, exclusões, Shadow e testes adicionais.

```text
Use a carteira Pole Position do Databank do AlgoMaker. Preserve todos os setups e parâmetros originais. Reproduza a carteira sem otimização nos últimos 180 dias UTC completos, mais aquecimento. Mantenha a referência do arquivo e o dimensionamento original. Execute com 4 workers. Apresente a paridade e a cobertura. Deixe a campanha pronta para seleção no Paper. Não autorize Live.

Databank banco=ID_DO_BANCO id=ID_DO_REGISTRO. Paper 100 USDT, proporcional, 180 dias.
Databank revisão=HASH_DA_REVISAO
```

Nomes repetidos abrem uma lista. Registros históricos sem a fonte verificada precisam de exportação aberta permitida pela licença ou da reimportação do .alg original. Arquivos bloqueados, referências ambíguas, carteiras aninhadas e instrumentos sem equivalência ficam bloqueados. O fluxo tradicional **Testar no Factory** continua disponível para reteste individual por ID, inclusive com definições ocultas.

A leitura por ID de recibo fica em **Consultar recibo .alg** no Databank. **Consultar recibo** atualiza o retrato e verifica a revisão. O último ID consultado fica disponível na sessão da aba. Os saldos da carteira não entram nas somas da conta selecionada. Signals exibe até 50 eventos recentes. Executions destaca os preenchimentos simulados desse recorte. O histórico completo da simulação continua no disco. Em Strategy → **Evidências**, abra o recibo JSON salvo no Databank ou um dos relatórios históricos abaixo. O leitor local não autentica arquivos de terceiros.

## Verificação de 17/12/2026

Em relação a Syfra `69e4545` e worker `325b768`, o recibo de 20/06/2026 até 17/12/2026 UTC exclusivo, com aquecimento anterior, apresentou paridade nos 165 setups em 47 contratos. O teste de integração usou uma carteira temporária de 23.100 USDT, regras originais, 58 lotes públicos gravados e relógio fixado 899.999 ms depois do último lote. Houve uma entrada elegível nesse último lote. A taxa foi reconciliada e a retomada preservou a operação sem duplicação. O histórico anterior abaixo usa outra captura. Nenhum desses testes demonstra desempenho econômico prospectivo.

Para reproduzir a verificação de contrato, execute `python3 -B -m unittest research.tests.test_imported_campaigns research.tests.test_alg_portfolio` e `npx vitest run src/research/campaignCatalog.test.ts`. Confira a rejeição de conta trocada, prova incompleta e saldo divergente, bem como a independência de setups com o mesmo símbolo. A versão do Monitor faz parte da proveniência de alguns modelos antigos. Confira a compatibilidade antes de reutilizar um perfil de reversão.

## Medições anteriores

A referência de código é Syfra `6756830` e zustmme `f58da03`, com alterações locais anteriores, inclusive Observe. O [inventário](../validacao/evidencias/alg-inventario.json) identifica a composição original e a restrição do Monitor legado de 15 minutos. Os resultados detalhados de [Pole Position](../validacao/evidencias/alg-pole.json), [Setup 3587](../validacao/evidencias/alg-individual.json) e [carteira de cruzamentos](../validacao/evidencias/alg-alternativa.json) incluem as versões, hashes dos dados, executores, custos, primeira divergência e estado por membro. A [segunda carteira](../exemplos/alg-alternativa.alg) é uma fixture nova com duas estratégias e capital de 1.300 USDT. Ela foi gerada para verificar composição e independência. O teste não recebeu uma segunda carteira institucional.

O SHA-256 de Pole Position é `6e4c7910b595b94511241d98d8b628d88473ff9afc488ffe404ae70d96782deb`. O exportador era 0.0.215. O inventário local confirmou autorização de backtest e portfolio na instalação 0.0.219. Ambos os RPCs executaram em banco descartável. Os métodos MCP existentes e a ativação de licença foram preservados. A reprodução compara a interpretação do arquivo pela versão instalada. Não foi executado o binário 0.0.215.

Usei a captura pública Bybit Linear de 13/06/2026 até 14/12/2026 UTC exclusivo. O corte dos 180 dias foi 17/06/2026 00h UTC. O Factory agregou LAST de 15 minutos em buckets UTC completos e verificou MARK, funding, catálogo e continuidade do LAST. A captura começa quatro dias antes do corte. O período inclui dados já explorados pelo exportador. Trata-se de um diagnóstico retrospectivo. As regras de lote vêm de um catálogo pontual posterior, aplicado como cenário fixo de elegibilidade. A disponibilidade original intrabar e as mudanças históricas de mínimos não estão comprovadas.

| Intervalo | Importados e retestados | Paridade individual | Barras anteriores | Convergência nativa exigida | Com entrada A | Com entrada B |
|---|---:|---:|---:|---:|---:|---:|
| 30m | 39 | 39 | 192 | 224–1.536 | 39 | 0 |
| 1h | 27 | 27 | 96 | 224–1.544 | 27 | 0 |
| 2h | 69 | 69 | 48 | 160–1.600 | 69 | 0 |
| 4h | 30 | 30 | 24 | 192–1.592 | 20 | 0 |
| Total | 165 | 165 | | | 155 | 0 |

- **Referência nativa.** O `backtest.run` por ID e o `portfolio.run` com `merge_type=simulated` foram executados com as definições originais. O consolidado publicou 8.818 operações, 4.082,03 USDT líquidos e patrimônio final de 11.082,03 USDT. A API expõe uma seleção de até 800 operações da carteira e ajustes de janela para 95 séries. A comparação integral das operações usa as respostas individuais. O consolidado nativo coincide em contagem e líquido com o replay sem restrição de saldo. Ele não demonstra admissibilidade simultânea com margem compartilhada.
- **Replay.** O worker usa `StrategyDef`, `engine_v2`, custos registrados, precisão OHLC e os próprios 165 dimensionamentos nativos. Horários, lado, reversões via pernas, preços, quantidades, motivo de saída, execução maker/taker, taxas, slippage e P&L são comparados por operação. Equity é conferida nos pontos publicados pelo RPC. A tolerância numérica é 1e-8 absoluto ou 1e-10 relativo. O drawdown publicado tem quatro casas e tolerância de 0,000051 ponto percentual. O líquido consolidado tem tolerância de 0,00501 USDT devido aos centavos publicados. Identidades e horários exigem igualdade. Sinais e equity anterior ao encerramento artificial foram comparados em três prefixos por membro. O RPC não entrega uma série independente de todos os sinais. Ambos os caminhos utilizam o mesmo motor.
- **Aquecimento.** O primeiro valor finito de uma expressão pode anteceder a convergência. Em 150 dias, o primeiro desvio do adaptador inicial apareceu na saída de índice 200 da SMA da carteira alternativa. O RPC usou 218 barras, correspondentes às 168 de `engine_v2.warmup_bars` mais 50 de contexto. O adaptador passou a respeitar esse recorte. A referência consolidada nativa pode usar seu próprio aquecimento. A verificação adicional de 150 dias no Pole Position ainda encontrou 85 membros sem convergência no início. Com 180 dias faltou histórico anterior para todos. Para cobrir a maior exigência com a mesma janela, obtenha pelo menos 1.592 candles de 4h anteriores ao corte, além do contexto nativo quando disponível. Uma mudança de dados exige outra revisão.
- **Paper histórico e Shadow.** O teste mantém as oportunidades e preços nativos, descarta 1.824 entradas anteriores à convergência e admite as demais em ordem cronológica. O modo original aplica o lote gravado e o passo do contrato. Com `crypto_use_balance=true`, todos os membros apresentaram quantidades constantes no livro nativo. A carteira registra `sized_for_capital=7000` e patrimônio individual de backtest de 10.000. Para os lotes fixos proporcionais o fator 100/7.000 é aplicado uma única vez antes do arredondamento para baixo. Essa comparação mantém os mesmos sinais e preços de saída. Não demonstra como proteções monetárias recalculadas se comportariam em quantidades diferentes.
- **A.** Com 7.000 USDT, 6.994 entradas, 6.895 saídas e 99 posições marcadas. Patrimônio final simulado de 10.064,96 USDT, incluindo 52,87 em aberto. Taxas de 325,22 e funding líquido de −2,33 USDT na convenção de custo. O drawdown marcado foi 2,68%. Dez membros de 4h não aqueceram a tempo. **B.** Com 100 USDT, 751 recusas de quantidade mínima e 6.243 de nominal mínimo, sem entradas. Os dois livros têm o mesmo hash de oportunidades, saldos e identificadores independentes. Não há PF calculável em B.
- **Custos.** O slippage do motor já integra os preços. A simulação do destino usa as taxas gravadas por execução e funding histórico pelo MARK. O swap da referência nativa não é somado ao funding. Não se estimam spread intrabar, fila de maker, liquidação ou impacto de mercado a partir de OHLC. Posições marcadas como `eof` pelo backtest permanecem abertas na carteira. Colateral simulado a 1× com reserva de custos, saídas antes de entradas e desempate pela ordem original. A carteira não herda vagas, filtros, saídas ou saldo de outras campanhas.
- **BingX.** A projeção pública local de 15/12/2026 cobriu 42 símbolos e 150 membros. PUMPFUNUSDT, SHIB1000USDT e TRUMPUSDT ficaram sem par exato. O multiplicador de 1000PEPEUSDT e 1000BONKUSDT não foi comprovado. Nenhum setup foi homologado ou autorizado para dinheiro real. As recusas dos livros A e B usam o catálogo Bybit, sem inferência de mínimos ou margem na BingX.

## Persistência e Monitor

O Databank mantém a importação transacional e acrescenta o arquivo aberto verificado em `research/alg/sources` no diretório de estado. Revisões, vínculos da captura e recibos são aditivos em `revisions`, `feeds` e `runs`. O manifesto associa cada ocorrência ao ID de origem, ID remapeado, ordem, hash de definição, custos e política. Os resultados e a revisão não são sobrescritos. Os bancos legados permanecem intactos. O Monitor grava os hashes dos lotes e os checkpoints na base SQLite da carteira selecionada. Cada ocorrência tem sua própria identidade, mesmo no mesmo contrato. Guarde os arquivos privados e históricos com acesso restrito.

O Monitor Paper usa a seleção registrada no controlador, a trava da carteira e os controles usuais de pausa e retomada. Uma retomada exige a série original, inclusive os lotes já consumidos. Pausar entradas mantém as saídas. Um reset bloqueia novas entradas e mantém a gestão das posições já admitidas. Simulações isoladas antigas conservam os recibos para consulta.

O adaptador de acompanhamento consome lotes locais atômicos em `alg-market/closed/<fechamento_ms>.json` a cada 15 minutos desde o fim da captura. Cada símbolo deve declarar disponibilidade em milissegundos, LAST fechado em ordem OHLCV, MARK e funding do instante. Use zero apenas quando confirmado. Exemplo de esquema com dados sintéticos.

```json
{"market":"bybit_api/linear/LAST","at":1800000,"quotes":{"TESTUSDT":{"symbol":"TESTUSDT","available":1800100,"last":[10,11,9,10,20],"mark":"10","funding":"0"}}}
```

O padrão usa lotes locais. A opção **Coletar LAST, MARK e funding públicos da Bybit** no formulário congela `paperFeed=bybit-public` na revisão. Somente após aprovação e confirmação do Monitor Paper o coletor chama o leitor público do worker, sem autenticação, em janelas de até um dia. Cada execução guarda sua captura pública em `monitor/market/<pedido>`. Ausência de candle, funding devido ou relógio incompatível impede o avanço. O teste injetou respostas simuladas, sem conexão pública durante a validação. A coleta contínua ainda requer observação operacional. Os sinais prospectivos são avaliados em prefixos encerrados e as execuções simuladas de cada barra tornam-se conhecidas no fechamento. O replay histórico usa horários de entrada da referência e saídas de proteção no fechamento da barra. A paridade de tempo de admissão e de fills prospectivos não está homologada.

Na simulação isolada anterior, o Shadow opcional recebe o mesmo lote de oportunidades do Paper. Ambos gravam um único fechamento transacional com cursores e saldos separados. O ensaio sintético de 16 lotes com reinício após o oitavo confirmou os 16 registros nos dois livros. Com 165 membros, os tempos locais p50, p95 e p99 foram 45,33 ms, 1.444,44 ms e 1.807,43 ms. A prova de 100 lotes do livro isolado mediu 1,14 ms, 2,35 ms e 2,38 ms, CPU de 0,136 s e pico do processo de 254.200 KiB. Os 8.873 eventos esperados foram registrados. O custo de coleta pública, o impacto em outros serviços e a ausência de bloqueio do observador sob carga prolongada não foram medidos.

## Estado de aceite

| Etapa | Verificação | Pendência |
|---|---|---|
| Databank e pesquisa | Três importações reais de arquivo, reimportação, nomes iguais em bancos diferentes, revisão parcial, adulteração, rejeição de incompatíveis | A licença do banco descartável recusou exportação com HTTP 403. O ciclo de exportação e reimportação nativa em outro banco segue sem confirmação. |
| Reprodução sem busca | 165, 1 e 2 membros com paridade individual em histórico real, sem mudança de código | Nos três arquivos a janela de 180 dias tem aquecimento insuficiente. Nenhum foi promovido. |
| Paper e Shadow | Histórico real, reinício simulado, validação da coleta e drenagem de um Paper temporário em revisão reduzida de 90 dias | Observação prolongada, paridade prospectiva e histórico anterior à janela. |
| BingX | Catálogo local, codificação e transporte simulados, intervenções, proteção, pausa e reconciliação em One-way e Hedge | Integração de conta, política de proteção por membro, homologação e autorização independentes. |
| Distribuição | Build, tipos, testes locais de navegador e inspeção de ZIP | Instalação em macOS e observação operacional. |

## Homologação, ativação e recuo

1. Confira o hash, fonte, catálogo, relógio, corte, precisão e executores. Refaça a revisão com histórico suficiente, sem divergências ou membros implícitos. Conserve a pesquisa de 180 dias como evidência parcial.
2. Selecione no Paper a carteira pretendida e confira o saldo antes de iniciar. Reconcilie a cada lote o cursor, taxas, funding, posição líquida por símbolo, exposição bruta e perdas de eventos. Inspecione diariamente atrasos, alterações nos filtros da corretora, lacunas de proteção e recusas por setup. Pare novas entradas se houver divergência.
3. **Solicitar autorização Live** registra apenas uma pendência local. O reconciliador aceita One-way e Hedge com transporte injetado e ordens a mercado. A validação usou conta simulada e codificador BingX com transporte falso. Não há ativação pelo chat ou pelo arquivo. O adaptador ainda requer integração operacional com o responsável pela conta, snapshots de propriedade, custos, proteções e autorização independente vinculada ao hash de conta, ambiente, campanha, revisão e política. Maker, hybrid e stops/alvos reais simultâneos por membro não foram homologados. Não conecte a conta antes de cobrir essas pendências. Intervenções externas, timeouts, ordens abertas ou perda de proteção bloqueiam nova exposição. Uma reversão exige confirmação de zeragem antes da próxima perna. Compensação virtual não gera fill.
4. Para recuar, bloqueie novas admissões, mantenha o código e as proteções das posições em gestão até reconciliação, aguarde o encerramento das posições simuladas e preserve `research/alg`, `research/databank-tests` e os arquivos de mercado. Restaure juntos o Syfra e o worker compatíveis, sem apagar banco, ordens, histórico ou outros serviços. Não reinstale ou reinicie a campanha em operação como parte da validação.

## Reprodução

Use uma pasta de teste com o .alg indicado e as capturas públicas disponíveis. As simulações criam bancos e carteiras temporários e não selecionam a conta da topbar. A prova de carga separa 100 lotes sintéticos de 165 intenções da simulação do Monitor com reinício após oito de 16 lotes. Os tempos são observações locais, não limites garantidos. A simulação não estabelece benefício econômico ou autorização.

```sh
export ALGOMAKER_PYTHON="$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python"
mkdir -p .state/alg-lab
export TMPDIR="$PWD/.state/alg-lab"
python3 -B -m validation.motor --status
"$ALGOMAKER_PYTHON" -B -m validation.alg_lab --source "$HOME/Projects/ALGOMAKERS/Pole_Position/Pole_Position_carteira.alg" --output .state/alg-lab/replay
python3 -B -m unittest research.tests.test_alg_portfolio research.tests.test_databank research.tests.test_databank_factory
npm run validate -- plan --base HEAD
npm test
npm run build
node tests/alg.browser.mjs
npm run test:system-browser
npm run validate:matrix
python3 -B packaging/macos/build_zip.py --output .state/alg-lab/kit.zip
python3 -B -m validation run --base HEAD --archive .state/alg-lab/kit.zip
```

Para a segunda janela acrescente `--days 150` e use outro diretório de saída. Para o navegador, indique `PLAYWRIGHT_MODULE` e `CHROME_PATH` quando não estiverem no caminho padrão. Os hashes de revisão incluem IDs do banco descartável. Compare os dados de entrada, o hash de oportunidades e os resultados por ocorrência, sem exigir o mesmo identificador de conta ou duração.
