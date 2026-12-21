# Auditoria da Sweep V6-A e validação em Paper

[Documentação](../README.md#validação) · Validação

O estudo usa o perfil congelado da [regressão](../referencia/sweep-v6.md), sem indicadores adicionais. A implementação de pesquisa está em `research/sweep_validation/`. O worker fornece a QuantInsight integrada, AlgoMaker, os simuladores e o Monitor. A única adição ao zustmme para esta etapa é um exportador independente de recibos Paper. A [cópia instalável](../../research/runtime/sweep-validation.patch) não é carregada pelos serviços.

Compare o [perfil de validação](../exemplos/sweep-v6-validacao-paper.json) com o [exemplo Paper](../exemplos/sweep-v6-paper.json) antes de reproduzir o estudo. O período, o capital e os critérios dos dois arquivos são diferentes.

Nas novas exportações de `validacao-v6.zip`, o [gerador](../../research/sweep_validation/publish.py) mantém a estrutura do repositório. Procure os perfis em `docs/exemplos/`, o guia em `docs/referencia/` e a auditoria em `docs/validacao/`. Relatórios anteriores à reorganização guardam esses quatro arquivos diretamente em `docs/`. Para conferir o hash do guia, use a cópia da mesma revisão do relatório.

## Escopo da validação

O estudo avalia somente a V6-A. Ele preserva os controles aleatórios, a avaliação por janelas, os testes de prioridade das saídas e o efeito dos horários de recebimento. A execução ocorre fora do Factory operacional. Os relatórios de 13/12/2026 pertencem ao protocolo anterior e continuam arquivados. Consulte a revisão `595852a` para interpretar aqueles resultados.

## Como reproduzir

Na raiz do Syfra, use o Python do AlgoMaker 0.0.219 configurado por `../zustmme/ops/start-worker.sh`. O script abaixo resolve os mesmos caminhos. É necessário manter o arquivo de preços de origem e a pasta original `.state/sweep-v6/`. Os dados de entrada permanecem em `.state/validacao-v6/`. Os relatórios, livros, rankings e caches do estudo individual ficam em `.state/validacao-v6/individual/` para preservar as execuções anteriores.

```bash
run=research/sweep_validation/run.sh
bash "$run" audit
bash "$run" test
# Só para preencher páginas públicas ausentes. Nenhuma credencial é usada.
bash "$run" public --workers 10
# Com o cache preenchido, a reprodução é inteiramente local.
WORKERS=8 SEEDS=1000 bash "$run" offline
```

O perfil operacional da carteira ativa permanece intocado. O fluxo não envia pedidos ao controlador. A leitura dos sinais usa a versão instalada do AlgoMaker e o diretório do Factory no início do caminho de importação. O replay da carteira usa o diretório do Monitor e um SQLite em memória. Não há conexão com o Executor. As leituras de status e dos bancos de origem usam somente leitura.

Para executar as etapas individualmente, após a auditoria e o preenchimento dos dados, use os comandos abaixo. O controle guarda as máscaras realizadas por semente, contrato e saída, além das trajetórias unitárias. Com os mesmos arquivos e código, ampliar o número de sementes aproveita os caminhos já conferidos. A extensão preserva o prefixo já calculado. A seleção recusa substituir um manifesto congelado divergente.

```bash
run=research/sweep_validation/run.sh
bash "$run" inventory
bash "$run" signals --workers 10
bash "$run" control --seeds 100 --workers 3
bash "$run" control --seeds 1000 --workers 3
bash "$run" selection train --workers 2
bash "$run" selection forward --workers 6
bash "$run" wallet
bash "$run" analysis
bash "$run" integrity
bash "$run" publish
```

O HTML local está em `report/index.html`. Há relatórios Markdown no mesmo diretório e em `r1/`, `r2/`, `r3/`. O pacote `validacao-v6.zip` reúne relatórios, tabelas CSV, manifestos, trilhas de decisões e hashes. Os candles brutos, caches de cálculo e bancos de origem permanecem no ambiente local. Os arquivos originais da campanha e o relatório da V6 anterior não são sobrescritos.

## Contabilidade e amostras

A auditoria lê somente o livro da V6-A de cada contrato e saída no arquivo original. Confira os totais em `audit/accounts.csv` e `audit/universes.csv`. A verificação concilia o resultado bruto, os custos, o funding e as posições abertas com a variação de equity. A ativação da memória deve preservar as decisões, a cobertura e a contabilidade.

## Universo, relógios e especificações

O catálogo de referência é o de 13/12 às 00h50 UTC. Aplica-se a data real de lançamento, com início na primeira abertura completa. O histórico LAST começa em 12/06 para aquecimento e termina em 13/12 às 00h UTC, fim exclusivo. O fluxo da QuantInsight é contínuo até 12/11, com reinicialização após lacuna. O último bloco reutiliza as decisões originais da regressão. Antes da seleção são exigidos até 384 candles de aquecimento consecutivos disponíveis desde a listagem. Trechos incompletos ficam fora das respectivas avaliações. Não há interpolação. A primeira reação de uma nova listagem depende da confirmação dos pivôs e do ATR.

A captura privilegia o arquivo da campanha, em seguida os arquivos anteriores que se sobrepõem e, para o prefixo restante, páginas públicas de LAST, MARK e funding. `audit/origins.csv` registra as fontes e os hashes. `audit/market.csv` registra a cobertura e os intervalos de funding observados. Os campos de disponibilidade distinguem data econômica, captura retrospectiva e recebimento real no Monitor.

Os catálogos locais começam em 28/11. O primeiro inclui CTCUSDT, DRIFTUSDT, GUNUSDT, MAVIAUSDT, PUFFERUSDT, RLUSDUSDT e SNTUSDT, ausentes no catálogo fixado. A análise das especificações compara os 14 catálogos locais e a grade de cada evento com os avisos públicos de [30/06](https://announcements.bybit.com/es-MX/article/change-tick-size-for-usdt-perpetual-contract-jun-30-2026-blt903043ec0835c5e9/), [18/07](https://announcements.bybit.com/en/article/change-tick-size-for-usdt-perpetual-contract-jul-18-2026--art2c7f982380fe/), [11/08, lista 1](https://announcements.bybit.com/en/article/change-tick-size-for-usdt-perpetual-contract-aug-11-2026--art4f47b6648755/), [11/08, lista 2](https://announcements.bybit.com/en/article/change-tick-size-for-usdt-perpetual-contract-aug-11-2026--art0ae2431459d9/), [12/10](https://announcements.bybit.com/en/article/change-tick-size-for-usdt-perpetual-contract-oct-12-2026--art5c4a8b8eef37/) e [20/11](https://announcements.bybit.com/en/article/change-tick-size-for-usdt-perpetual-contract-nov-20-2026--art2a243e629ca8/).

O detector base, o dimensionamento e os simuladores mantêm a convenção do catálogo fixado. A validação de OHLC em ticks no veto usa as mudanças documentadas. Para BEATUSDT, há uma descontinuidade sem data comprovada depois do aviso de agosto. Nesse período a grade anterior à regressão fica indisponível. A terceira janela mantém exatamente a classificação da campanha original. A comparação não cobre de forma integral a composição histórica, o tick dos fills, a margem e os intervalos de funding vigentes em cada data. O viés de sobrevivência é material. As telas de disponibilidade do worker podem rejeitar um livro se o intervalo final de funding indicar um pagamento ausente.

## Controles aleatórios

O controle usa exclusivamente os eventos comparáveis, antes de ocupação e saída. Para cada número de rodada, símbolo, lado e índice de semente, o gerador Python usa o inteiro SHA-256 de `20261213|rodada|símbolo|lado|índice`. A amostragem é sem reposição, com a mesma quantidade de vetos em cada grupo. A máscara de sinal é compartilhada pelas três saídas. Um grupo sem vetos ou com veto total fica fixo. A fração usa grupos não vazios de eventos comparáveis. É um diagnóstico retrospectivo condicionado à frequência, sem acesso pelo Monitor ou pela seleção.

Cada entrada isolada usa o ledger original do worker até o encerramento ou o corte. Só a cauda sem posição é dispensada. Para cada máscara, o simulador reprocessa os sinais em ordem, saldo, posição ocupada, impossibilidade de reentrada na mesma barra e mínimo de caixa. Reconstitui as mudanças da equity e a exposição. Por contrato e saída com cobertura, o verificador confronta trades, posição aberta, funding e todas as marcas com o simulador completo para a V6-A e a primeira máscara aleatória. Uma trajetória unitária incompleta retira esse contrato e saída de todas as máscaras desse controle. As exclusões constam de `control/r*/exclusions.csv`.

O drawdown do controle é calculado sobre a soma temporal das equities independentes. A exposição é a fração de intervalos em posição, contando ao menos uma barra para fills e saídas intrabar. Os percentis são relativos ao PnL das máscaras e dão meio peso aos empates. Não são probabilidades de lucro. O consolidado soma o mesmo índice de semente nas três rodadas antes de calcular quantis.

## Formação e seleção

| Rodada | Formação UTC | Avaliação UTC |
|---|---|---|
| 1 | 16/06–13/09 | 14/09–13/10 |
| 2 | 16/07–13/10 | 14/10–12/11 |
| 3 | 15/08–12/11 | 13/11–12/12 |

A pesquisa pura avalia a V6-A com as três saídas predefinidas nos 90 dias de formação com o ledger Paper. PF estritamente acima de 1,20, perdas definidas, drawdown estritamente abaixo de 5% e livro completo são exigidos. Não há treino de parâmetros nem indicadores técnicos. O PF é ordenado como fração exata e o identificador desempata. As listas por versão são seladas em `selection/r*/frozen.json` com os hashes da formação. A avaliação de 30 dias conserva inclusive as aprovações que perderam dinheiro ou ficaram sem trades. Cada posição aberta entra na marca final e não passa para a próxima fase. As duas versões começam sem exposição. A última janela já havia sido examinada.

Os pisos de 10, 20 e 30 usam somente a contagem na formação. Igualdade passa. A referência continua sem piso. O HHI de concentração soma os quadrados das frações de candidatas por contrato. O relatório separa indisponibilidade, piso insuficiente, nenhum fechamento, expectativa não positiva e demais critérios financeiros. As somas independentes variam com o número de aprovadas e não indicam retorno de um capital comum.

## Carteira e relógio observado

O estudo reutiliza as funções de admissão e de execução do Monitor em SQLite temporário. O modelo é de ordens a mercado, com compra a LAST mais um tick, venda a LAST menos um tick, slippage de 2 bps, taxas de 5,5 bps por lado e funding antes das execuções na abertura. Gaps usam o primeiro preço da barra e o stop tem prioridade em empate intrabar. O valor de equity e o drawdown são amostrados no fechamento de 15 minutos. T8 e T16 contam a partir do fechamento que gerou a entrada. Uma saída impede reentrada na mesma abertura.

A hipótese principal habilita admissões simuladas com o perfil Sweep arquivado de 100 USDT, 20 USDT por posição, alavancagem de 1 e até cinco posições simultâneas, uma por contrato. A sensibilidade de 400 USDT usa a margem por vaga do MSS Paper, com carteira inicialmente vazia. Nenhuma das duas importa posições ou saldo corrente da outra estratégia. PF e preferência por 3R compartilham a lista. A preferência troca a posição da candidata 3R com a primeira do mesmo símbolo, mantendo a ordem das demais. Se a entrada não for elegível, tenta-se a próxima alternativa admissível. O relatório registra tentativas bloqueadas por candidata e conflitos por evento.

O relógio observado cobre só os eventos arquivados também conciliados em Paper. A primeira decisão possível é aproximada pelo recebimento do candle. A entrada usa a abertura do primeiro minuto a partir desse instante, respeitando o limite de 120 segundos, e somente os extremos posteriores. A marca do início da barra de 15 minutos é a aproximação disponível até seu fechamento. Taxas e saídas posteriores seguem os critérios da simulação ideal. Faltam o livro real, latência efetiva de cada decisão e a sequência de quotes do Monitor. Ausência de recibo não demonstra ausência de oportunidade. Os três registros de recebimento não são somados.

## Incerteza e ativação

O bootstrap circular pareado sorteia blocos de cinco dias dentro de cada janela de 30 dias, com 10.000 reamostragens. Todos os ativos e as duas políticas de um dia permanecem juntos. Os limites de 95% usam percentis de 2,5% e 97,5%. O consolidado também testa três e dez dias. Os intervalos condicionam-se às listas e ao universo observados. O controle usa a média diária das sementes. Com apenas três janelas, formações sobrepostas, dados revisados e vários contrastes, nenhum resultado constitui confirmação independente.

O plano prospectivo em `prospective/frozen.json` registra a compilação, os critérios e o hash de `prospective/profile.json`. Nenhum pedido foi enviado. Para o teste controlado, foi prevista uma carteira Paper dedicada e sem posições anteriores. A ativação depende de controlador e Monitor com `sweep_v6_protocol=1`, entradas Paper autorizadas e a seleção congelada antes do primeiro candle elegível. Reserve 30 dias futuros intocados e registre o início após a inscrição. A carteira ativa não deve ser substituída. Não há promoção automática.

Depois que houver uma campanha prospectiva autorizada, o comando seguinte exporta as observações, o horário de recebimento, a decisão e o fill simulado para um novo arquivo. O banco de candles pode ser o do Monitor compartilhado. O banco da carteira deve ser o da campanha específica.

```bash
python3 -B ../zustmme/monitor/export_sweep_validation.py \
  "$wallet_db" "$candles_db" "$campaign_id" "$new_output_jsonl"
```
