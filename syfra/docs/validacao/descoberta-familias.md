# Fase 3.5 · Descoberta e generalização de vantagens estatísticas

[Documentação](../README.md#validação) · Validação

**Resultado do piloto.** Nenhuma das seis famílias teve média positiva aos preços de referência no período posterior. Os custos consumiram 279 dos 372 resultados brutos positivos. Houve 93 resultados líquidos positivos entre 1.188 avaliações. A evidência é insuficiente para recomendar uma estratégia, alterar o Factory ou atribuir peso às métricas.

O estudo mede oportunidades em três contratos, somente em posições compradas, intradiárias e com saídas por duração. Não permite generalizar para outras direções, gestão de posição, mercados ou regimes. A fase 3 continua disponível em [Inteligência de seleção](inteligencia-selecao.md).

## O que os dados mostram

| Família | Bruto posterior | Líquido posterior | Aprovadas pelo Factory | Líquido das aprovadas |
|---|---:|---:|---:|---:|
| Rompimento | −0,8603 | −2,8228 | 0 | — |
| Momentum | −1,0543 | −4,7249 | 0 | — |
| Reversão à média | −0,2821 | −1,5668 | 28 | −0,1442 |
| Estrutura | −0,0486 | −0,0964 | 10 | −0,2546 |
| Tendência | −1,5875 | −4,9955 | 0 | — |
| Volatilidade | −0,0625 | −1,2422 | 11 | −1,4212 |

Valores médios em USDT por regra, contrato, janela de 30 dias e saída. As 52 avaliações inativas permanecem no denominador. As 54.029 operações posteriores são simulações sob regras comuns. As configurações compartilham ativos, períodos e sinais. Somar os resultados como se fossem uma carteira financiada produziria uma interpretação incorreta.

- **Geração.** Reversão à média e volatilidade tiveram médias brutas positivas na formação e negativas no período posterior. Em todas as famílias houve casos individuais positivos antes dos custos. A evidência de vantagem recorrente permanece insuficiente.
- **Viabilidade.** Em média por avaliação, o resultado de referência foi −0,7038 USDT. Spread consumiu 0,4660, derrapagem 0,3623, arredondamento de preço 0,2653 e taxas 0,9963. O funding médio foi −0,0064 e o líquido −2,8001. Em 75% dos casos inicialmente positivos, o resultado deixou de ser positivo após os custos.
- **Seleção.** O worker aprovou 49 avaliações, reprovou 1.099 e marcou 40 como indisponíveis para aprovação. Das 49 aprovadas, 15 tiveram resultado líquido positivo posterior. As 78 positivas restantes não foram aprovadas. A maior vantagem relativa do Factory apareceu na reversão à média, com +1,1814 USDT sobre o controle de vagas, média absoluta negativa e cauda ajustada de 0,69. Sem aprovações, o efeito seletivo fica indisponível.
- **Generalização.** A associação de estabilidade com o líquido foi positiva nas três janelas de momentum e reversão à média e negativa nas três de tendência. Para menor sensibilidade, o sinal foi positivo nas três janelas de rompimento, momentum e reversão à média. Nenhuma política desses dois tipos passou pelo controle de multiplicidade. Menor atividade pode reduzir custos e variação entre parâmetros. A associação isolada não identifica a causa.
- **Busca.** Na amostragem de reversão à média, com 1, 3 e 6 tentativas, a média do melhor resultado de formação foi +0,452, +0,637 e +0,639 USDT. Sob calendários permutados, o melhor resultado médio também cresceu de −0,132 para +0,248. O desempenho posterior da regra escolhida passou de +0,235 para −0,138. Esse contrafactual estima quanto a busca pode elevar o máximo mesmo sob as permutações. A sequência de configurações e o tamanho da busca variam juntos.

## Reproduzir e abrir no Syfra

A janela **Evidências → Abrir relatório JSON** lê `.state/validation/familias.json`. Selecione uma família na tabela para examinar a decomposição, as janelas, as comparações contra sorteios, o orçamento e as correlações. O leitor não envia o arquivo para um servidor e não oferece ações sobre contas. A validação criptográfica e o recálculo são feitos pelo comando de verificação.

Com o recibo local disponível, execute na raiz do Syfra

```sh
python3 -B -m validation run --change validation/examples/discovery.json --fresh --json > .state/validation/familias.json
python3 -B -m validation.family_report --verify --export > .state/validation/descoberta-35.md
```

Para conferir um relatório específico, acrescente `--report ID` ao segundo comando. A opção `--export` grava no mesmo diretório os arquivos abaixo.

| Arquivo | Conteúdo |
|---|---|
| `custos-35.csv` | 1.188 resultados posteriores com identidade da regra, decisão, diagnóstico, componentes de custo, giro, limite total de custo e limite de taxa |
| `metricas-35.csv` | 1.296 linhas de métricas em 108 estratos com cobertura, Spearman e quintis |
| `tentativas-35.json` | 72 propostas com método, semente, regra original quando nativa, parâmetros efetivos e primeira ocorrência de repetições |

Para recriar os insumos, use o motor instalado, o worker e o QuantInsight da fase 2 e a exportação local em `.state/validacao-v6`. O produtor publica a receita antes da execução e usa até três processos descartáveis, um por contrato. Cada um tem orçamento de 900 segundos de CPU, 2 GiB de memória virtual e 32 MiB por arquivo. A consulta de licença é somente leitura.

```sh
mkdir -p .state/validation
python3 -B -m validation.motor --status > .state/validation/motor-35.json
python3 -B -m validation.discovery > .state/validation/descoberta-repeticao.json
```

O recibo usado no [protocolo](../../validation/examples/discovery.json) é `1012b84702019f48f89a9b9bf206dc081751879f80de25f5cbee720c5b631da9`. O estudo fixa a receita e os insumos por hash. Uma nova revisão do produtor requer comparar os arquivos e registrar a revisão correspondente. A primeira execução e a repetição entregaram hashes idênticos nas formações, operações, controles e escolhas. O registro de propostas foi ampliado na repetição para identificar explicitamente a primeira ocorrência de cada repetição.

## Origens e orçamento

O [adaptador de propostas](../../validation/family_sources.py) separa três caminhos de leitura.

1. O Generator do AlgoMaker 0.0.219 fornece a função nativa `random_strategy`. O produtor fixa o vocabulário de cada família e conserva a definição original e o período amostrado para 30 propostas. Recompila a condição de entrada, o dimensionamento e a saída no desenho comum. Assim é possível registrar inclusive propostas sem desempenho, antes de qualquer corte do Databank. Este experimento mede a amostragem restrita do Generator. O desempenho de suas estratégias originais completas e o funil interno de `generator.run` permanecem fora deste contraste.
2. A grade fornece 30 propostas declarativas validadas como `StrategyDef`. A função `imported` recebe uma definição serializada e o avaliador nativo calcula os eventos de entrada. Não foi necessário importar um banco operacional.
3. A estrutura de preço fornece 12 propostas externas com sinais V6-A já arquivados e variação do mínimo de corpo relativo à amplitude da barra. A função `external` exige disponibilidade no fechamento e rejeita horários conflitantes. As condições V6-A e o registro posterior usam relógio ideal reconstruído.

Em cada família, a amostragem e a grade percorrem seis tentativas cada, sem substituir descartes ou duplicatas. O orçamento inclui duas repetições internas e quatro coincidências entre métodos. A comparação de métodos conserva cada sequência. O efeito de família considera cada uma das 66 regras distintas uma vez por estrato. Cada método escolhe pelo maior líquido de formação entre as primeiras 1, 3 e 6 tentativas. Empates preservam a primeira ocorrência. A grade não é uma busca exaustiva.

A primeira proposta de tendência em ADAUSDT na formação inicial também passou pelas APIs de Backtest, Robustness, Walk-forward e Monte Carlo. A execução nativa usou 8.640 barras, 482 operações, três divisões e 100 simulações. Nenhum dos nove cenários de estresse passou no critério nativo. Essa referência tem calendário próprio e não alimenta os resultados Paper nem a escolha de parâmetros. O otimizador, ainda pendente na fase 3, não foi usado.

## Relógio e contabilidade

O piloto usa ADAUSDT, DOGEUSDT e XRPUSDT com barras de 15 minutos e 384 barras prévias para aquecimento. Os cortes de formação de 90 dias foram 14 de setembro, 14 de outubro e 13 de novembro de 2026 às 00h UTC. Os três testes seguintes têm 30 dias, com fim exclusivo em 13 de dezembro de 2026. Todos esses períodos já eram exploratórios. Nenhum dado posterior foi solicitado. Uma confirmação precisa de um protocolo separado e dados ainda não examinados.

Cada sinal nativo dispara na transição para a condição verdadeira. As regras comparam fechamento a EMA, RSI a um limiar inferior, ROC a um limiar superior, fechamento ao canal superior anterior de Donchian ou ao superior de Keltner. Para EMA e canais, o deslocamento é em pontos-base. Sem volume na exportação, o adaptador aceita apenas estas hipóteses de preço. A execução admite a entrada na abertura seguinte, mantém uma posição por vez e encerra após 8 ou 16 barras no mesmo dia UTC. O calendário impede operações abertas no corte. A regra de fechamento diário permite permutar dias completos.

O [adaptador Paper](../../validation/family_ledger.py) aplica o perfil arquivado de 100 USDT de capital e 20 de exposição nominal por entrada. Atribui o resultado às quantidades efetivas, com lote arredondado segundo o instrumento. Preços de referência são as aberturas de entrada e saída. O spread modelado desloca um tick em cada lado. A derrapagem de 2 pontos-base incide sobre as cotações deslocadas. O residual até o fill é o arredondamento de preço. As taxas são de 5,5 pontos-base sobre o giro efetivo. O funding é assinado e a liquidação da barra de saída precede o fechamento. A soma é conferida operação a operação contra o worker e depois contra o patrimônio final. Não há observações reais de bid e ask.

Em `custos-35.csv`, `breakEvenBps` é o custo total de equilíbrio em pontos-base do giro, igual ao resultado de referência positivo dividido pelo giro e multiplicado por 10.000. `maxFeeBps` mantém os demais custos realizados e substitui a taxa pelo máximo de equilíbrio. Na igualdade a expectativa é zero. Campos vazios indicam ausência de giro ou de margem positiva. Esses limites mantêm fixos os fills e o tamanho das posições.

## Inferência e extensão

Os calendários de controle usam 999 permutações de dias por janela com a mesma permutação aplicada às regras e aos ativos. Preservam horários UTC, número de entradas, lado, duração, capital e restrição de lote. O controle é condicional à frequência realizada. Mede alinhamento com os dias do período e mantém a exposição direcional. As hipóteses compartilham dados e não constituem réplicas independentes.

A formação produz métricas e decisões antes da leitura dos resultados do respectivo teste. A [análise](../../validation/generalization.py) reutiliza os postos com empates, quintis e correlações da fase 3. A sensibilidade usa a maior mudança absoluta do líquido dividido pela exposição nominal da variante. A grade local perturba atraso de entrada em uma barra, duração em uma barra para cada lado, período e limiar nos limites do domínio e tamanho nominal em ±10%. A hipótese de estrutura não tem período de indicador. O componente de risco cobre dimensionamento. Stops, alavancagem e outros controles precisam de domínios e adaptadores específicos.

O sorteio de seleção conserva as vagas por família, ativo, janela e saída. A aprovação é a do worker. As políticas experimentais usam o terço superior de estabilidade e o de menor sensibilidade. As prioridades aleatórias são comuns às aparições da mesma regra. A família estatística inclui cinco comparações por família de mercado, com referência e líquido contra dias permutados e três políticas contra vagas aleatórias. O limiar ajustado é de 5% para estes 30 testes. O estudo registra a multiplicidade local e mantém desconhecida a mineração anterior. A regra de recorrência exige também diferença líquida e associação orientada positivas nas três janelas. As outras dez métricas são descritivas.

Os seis diagnósticos distinguem insuficiência de cobertura, resultado posterior positivo com ou sem evidência seletiva, perda do lucro de formação, ausência bruta observada e consumo pelos custos. A classificação individual exige três operações em cada trecho e prioriza perda de persistência quando a formação era líquida positiva. As contagens contábeis independem dessa classificação. Apenas a comparação de família pode indicar seleção preliminar, exigindo as três janelas líquidas positivas, os dois controles temporais e a seleção do Factory com ganho ajustado e persistente. Nenhum diagnóstico aciona uma campanha.

Para novas modalidades, mantenha separados proposta, calendário de eventos conhecidos, preços de referência, fills, cartões de formação e rótulos posteriores. Use outra receita e o verificador correspondente. O núcleo aceita identificadores de família e origem sem depender de um indicador específico. A regra de declaração de eventos, o intervalo, a simulação de saídas e os controles devem corresponder ao novo mercado.

## Preservação

A equipe de pesquisa pode conferir hashes, cobertura e relógio a cada exportação e comparar custo, efeito por janela e associação após o fechamento do período. Inconsistências invalidam a medição. Deterioração exige revisão separada. A evidência operacional segue ausente. Para regressão, rode os comandos do [guia comum](validacao-continua.md) e os relatórios das fases 2, 3 e 3.5 com `--verify`.

A extensão vive em `validation/discovery.py`, `family_*.py`, `generalization.py`, protocolo, testes e leitor de Evidências. Para reverter somente a fase 3.5, remova seus registros, a permissão restrita de leitura de recibos no processo isolado, os módulos novos e a visualização de famílias. Preserve os arquivos da fase 3 e o histórico em `.state/validation`. Não há serviço a desinstalar ou estado de conta a restaurar.
