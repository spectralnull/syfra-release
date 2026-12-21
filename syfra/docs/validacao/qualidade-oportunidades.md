# Fase 4 · Qualidade das oportunidades de mercado

[Documentação](../README.md#validação) · Validação

**O piloto não demonstrou vantagem recorrente de entrada.** Todas as 13 comparações com retorno líquido médio positivo envolveram vendas. Em todas elas o controle que vende em horários equivalentes também apresentou retorno bruto positivo. Entre as 11 com cobertura suficiente, nenhuma superou o controle nas três janelas. Preservamos os períodos inéditos e as decisões atuais do Factory e do Monitor.

## Leitura dos resultados

| Pergunta | Evidência local | Limite de interpretação |
|---|---|---|
| O momento da entrada ajudou? | Das 234 comparações, 216 não demonstraram vantagem e 18 de estrutura tiveram cobertura insuficiente. O menor valor p unilateral foi 0,0302 e o menor ajustado foi 1. | Exploração em janelas conhecidas, com hipóteses correlacionadas e histórico de pesquisas anteriores incompleto. |
| O contexto importa? | 64 comparações tiveram pelo menos uma associação descritiva recorrente dentro de um regime. | O recorte é exploratório. Não foi testada uma política baseada nesses rótulos. |
| Os custos mudaram o sinal do saldo? | 123 grupos tiveram resultado monetário bruto positivo. Em 110 deles o líquido ficou nulo ou negativo. | A abertura é uma referência observada. A execução é simulada e depende de taxa, spread, derrapagem, grade e funding. |
| Uma saída diferente ajudaria? | A trajetória mede quanto do movimento favorável foi devolvido até cada horizonte, além do tempo e da ordem dos extremos. | Para atribuir o resultado à saída, é necessário testar outra regra causal sobre as mesmas entradas. |
| As regras persistentes eram independentes? | No DOGEUSDT T16, oito das nove entradas coincidiram e as posições compartilharam 32 horas. | A amostra é pequena e as duas regras têm forte sobreposição. |

Exemplo selecionado **após** a análise pelo maior retorno líquido médio. Em 545 vendas de retorno do CCI com barras de 60 minutos e horizonte de 32 barras, a referência teve +100,67 bps e o controle +67,30 bps. O líquido simulado foi +78,91 bps por evento. As diferenças brutas contra o controle foram +35,51, +114,62 e −49,69 bps por janela. O resultado agregado encobre a inversão na última janela. A única comparação líquida positiva com excesso positivo nas três janelas foi estrutura, venda, 15 minutos, H16, com apenas 28 eventos no total.

## Reprodução e leitura

Na raiz do Syfra, com a instalação local auditada, o arquivo histórico e os artefatos da fase 3.5 preservados, execute

```sh
python3 -B -m validation.motor --status
python3 -B -m unittest validation.tests.test_opportunities
python3 -B -m validation run --change validation/examples/opportunities.json --fresh --json > .state/validation/oportunidades.json
python3 -B -m validation.opportunity_report --verify --export > .state/validation/oportunidades.md
```

O comando de relatório lê o último estudo completo, ou o ID indicado com `--report ID`. Ele valida o registro, os hashes e a aritmética dos eventos, reconta coortes e reconcilia saldos e persistência. Para reproduzir os indicadores, os controles e a geração desde a origem, repita a execução com `--fresh` e compare os dez hashes em `data.artifacts` do verificador `opportunity-paths`. O ID da execução inclui horário e fontes. As evidências originais por conteúdo ficam em `.state/validation/v1`.

Abra **Evidências → Abrir relatório JSON** e escolha `.state/validation/oportunidades.json`. O leitor local permite alternar família, direção e intervalo. Expanda os detalhes para inspecionar estabilidade, tempo das excursões, devolução, custos, contexto e sobreposição. O leitor apresenta os dados do arquivo. O verificador em Python faz a conferência de integridade.

| Saída em `.state/validation/` | Unidade e conteúdo |
|---|---|
| `oportunidades.md` | Síntese, comparação por janela, diagnóstico e links para os dez arquivos JSONL comprimidos. |
| `oportunidades-4.csv` | Uma linha por família, direção, intervalo e horizonte. Controles, custos, concentração por ativo, p10, p50 e p90. |
| `regimes-4.csv` | Cada eixo, classe e janela entre casos com controle pareado. As medianas e os retornos de trajetória usam bps, os tempos usam horas e eficiência é uma fração. |
| `normalizacao-35.csv` | Todas as 1.188 avaliações anteriores, inclusive inativas, por regra, ativo, janela e saída. |
| `similaridade-4.csv` | 12.870 pares da fase 3.5 e 66.465 pares da fase 4. O arquivo de tentativas permite recuperar os parâmetros por identidade. |
| `tentativas-4.json` | Propostas, sementes, duplicatas, parâmetros efetivos e intervalos disponíveis. |

## Universo congelado e separação temporal

O protocolo [opportunities.json](../../validation/examples/opportunities.json) é registrado pelo executor comum antes da medição. A referência de origem é o recibo da fase 3.5 identificado por `1012b847…1da9`. O piloto lê apenas o arquivo local de mercado, contratos, custos, eventos e resoluções auxiliares com integridade conferida. As três janelas UTC começam em 14/09, 14/10 e 13/11 de 2026. O limite exclusivo é 13/12/2026 às 00h UTC. Cada janela tem 30 dias. Para avaliar os mesmos eventos em todos os horizontes, só os primeiros 28 dias fornecem entradas à comparação. Eventos posteriores continuam no arquivo, com percursos incompletos marcados como ausentes.

O universo é retrospectivo. ADAUSDT, DOGEUSDT, XRPUSDT, LINKUSDT e WETUSDT têm barras de 15 minutos e cobertura para compor barras de 60 minutos. O aquecimento usa 384 barras do intervalo em questão. Há 72 propostas recuperadas integralmente, inclusive duplicatas e regras reprovadas, e quatro de retorno após excesso do CCI. Total de 76 propostas, seis duplicatas e 70 regras distintas. O orçamento termina após a avaliação de todos os sinais congelados. O Generator do AlgoMaker 0.0.219 fornece períodos e o avaliador nativo executa as condições normalizadas. A hipótese efetiva consta em `spec`. As condições de venda espelham as de compra. Os seis modelos de estrutura seguem os eventos direcionais externos originais e só têm cobertura de 15 minutos.

Não houve seleção de parâmetros pelo resultado destas janelas. O protocolo bloqueia mudanças silenciosas de universo, relógio ou confirmação. Novas hipóteses requerem novo registro antes da medição, com hipóteses e orçamento definidos, congelamento da seleção antes do corte e confirmação em dados inéditos separados. Nenhuma janela reutilizada deve receber esse rótulo. Acompanhamento prospectivo permanece sem observações.

## Contratos e relógio

- [opportunity.py](../../validation/opportunity.py) recebe barras contíguas e tempos em milissegundos UTC. Aceita preço teórico, lado, volatilidade conhecida, distância de risco disponível antes da decisão, execução opcional e cálculo de extremos substituível. Uma estratégia pode fornecer eventos por instante disponível e direção, sem depender das regras ou do motor deste piloto.
- [event_market.py](../../validation/event_market.py) adapta os arquivos e o motor. A entrada teórica usa o fechamento que disponibilizou o sinal. A referência usa a primeira abertura observada a partir da disponibilidade, com latência adicional zero no piloto. O sinal é a transição para a condição. O adaptador verifica se os sinais no prefixo da série permanecem iguais depois de acrescentar barras. Cada horizonte H observa o fechamento teórico e a abertura de referência após H barras. A última barra contribui somente com o preço de abertura no limite.
- A abertura de último negócio é uma aproximação. Não há livro de ofertas, fila, latência observada ou garantia de preenchimento. Cada evento simula ordem a mercado de 20 USDT, capital independente de 100 USDT, quantidade segundo a grade do contrato, spread total de dois ticks, derrapagem de 2 bps e taxa de 5,5 bps por lado. O arredondamento é adverso. Funding assinado incide após a entrada até a saída inclusive. O líquido reconcilia saldo de referência menos spread, derrapagem, arredondamento e taxas, mais funding. Nenhum custo embutido no preenchimento é descontado duas vezes.
- MFE e MAE são o maior movimento favorável e o pior adverso desde a abertura, com sinal da posição. Os extremos incluem o zero inicial. Recuperação é o movimento final menos MAE. Devolução é MFE menos movimento final. A eficiência divide o movimento final pelo MFE positivo, admitindo valores negativos. Devolução de pelo menos 75% marca baixa captura neste piloto. Esses indicadores descrevem a trajetória e não garantem saída no pico.
- O módulo nativo de excursões é conferido contra as primeiras ocorrências dos extremos. As barras de 60 minutos usam sub-barras de 15 e três segmentos de WETUSDT usam dados de um minuto reconciliados com o OHLC pai. Cada tempo é um intervalo desde a entrada. Para um extremo na abertura, os limites coincidem. Sem movimento de um lado o tempo correspondente fica ausente. Extremos sem ordem resolvida permanecem ambíguos. Entre 347.574 percursos completos, 54.615 têm ordem ambígua. Há ainda 2.004 percursos censurados.
- Percentual e bps são retornos simples direcionais. A unidade de volatilidade divide pelo desvio dos últimos 16 retornos logarítmicos de uma barra. A unidade de risco usa a distância inicial de preço conhecida. Sem risco inicial definido nas durações fixas, ou sem uma escala de volatilidade positiva, a respectiva unidade fica indisponível.

## Controles, regimes e exposição

[event_stats.py](../../validation/event_stats.py) compara a média direcional bruta por evento à média de calendários permutados. Dos 226.583 sinais, 58.263 eventos distintos conservam os IDs que os originaram. Uma família conta uma vez por ativo, intervalo, instante e direção. A amostra conjunta contém ambos os lados, inclusive sinais conflitantes observados. O teste considera exposição unitária e duração fixa. A soma das operações hipotéticas sobrepostas não corresponde a uma carteira financiada.

Os 14 blocos de 48 horas são permutados dentro de cada janela em 9.999 sorteios, com semente 427101. Os sorteios são compartilhados entre ativos e hipóteses. Cada evento mantém direção, ativo, intervalo, horário UTC, frequência no conjunto, duração e posição dentro do bloco. O controle esperado inclui a identidade. A permutação preserva agrupamentos dentro do bloco, mas pode quebrar relações entre blocos e não controla dia da semana. A hipótese de permutabilidade limita a interpretação, especialmente em tendências prolongadas.

O piloto mede excesso médio sobre zero. Exige referência e excesso positivos nas três janelas, 30 eventos por janela, três ativos ou mais, concentração máxima de 60% dos eventos em um ativo e cauda unilateral ajustada abaixo de 5%. Bonferroni cobre as 234 combinações de família, intervalo, direção e horizonte, inclusive as de baixa cobertura. As regras dentro da família alimentam uma união de eventos sem eleição do melhor parâmetro. A correção não cobre pesquisas históricas desconhecidas nem escolhas posteriores de regimes. Os critérios pertencem exclusivamente a esta hipótese exploratória.

Os classificadores recebem somente barras fechadas na decisão e admitem extensões. Tendência divide a soma de 32 retornos logarítmicos pela raiz da soma dos quadrados, com limites de ±0,8. Volatilidade compara o desvio de dois trechos consecutivos de 16 retornos, com fator 1,25. Liquidez compara a última medida observada com a mediana das 32 anteriores por fator 1,5. Falta uma série comparável no arquivo, portanto não se atribui liquidez a partir de preços ou de volume fictício. Cada regime usa outros blocos com o mesmo rótulo e horário, excluindo o próprio evento. Uma associação descritiva recorrente exige 15 pares ou mais, média bruta e diferença positivas em cada janela. Não foi demonstrada interação causal.

[event_behavior.py](../../validation/event_behavior.py) distingue sinais de entradas admitidas. Para comparação comportamental em H8, mantém uma posição por regra, descarta conflitos simultâneos e espera passar a saída para readmitir. A fase 3.5 preserva os 54.029 encerramentos originais. A similaridade usa Jaccard de sinais e entradas com lado, de intervalos ocupados e de intervalos no mesmo sentido. Mede ainda as horas simultâneas e a integral do menor nocional absoluto por instante dividida pela menor exposição acumulada. Correlações de Pearson usam resultado diário realizado e sua parte negativa, com dias inativos iguais a zero e séries constantes sem correlação definida.

Pares com as mesmas operações não vazias, inclusive lado, nocional e líquido, recebem identificação exata. A indicação de forte sobreposição exige pelo menos cinco entradas em cada regra e coincidência de entradas e posições direcionais de pelo menos 80%. Foram 221 pares com forte sobreposição no H8 e 23 pares exatamente iguais, incluindo séries curtas. Os conjuntos podem se sobrepor. Na fase 3.5, das 396 combinações de regra, ativo e saída, 329, 43, 22 e 2 tiveram respectivamente zero, uma, duas e três janelas positivas. Os dois RSI de DOGEUSDT usam 27 e 28 períodos com o mesmo limiar 25, coincidência de sinais de 70%, de entradas e posições de 88,89%, correlação diária de 0,989 e de perdas de 0,736.

Bruto e líquido são apresentados em USDT, USDT por operação, bps do giro de entrada mais saída, bps do nocional de entrada, USDT por hora e bps por nocional-hora. Cada taxa agregada divide as somas. A margem após custos é o líquido em bps de giro. O custo máximo até o equilíbrio é o bruto em bps de giro quando há saldo bruto positivo. Denominadores vazios permanecem ausentes. Os indicadores de entrada usam média de retornos por evento, que pode diferir da razão entre somas.

## Preservação

O responsável pela validação deve conferir a cada nova exportação a versão, o protocolo, a cobertura, os custos e hashes, a estabilidade dos sinais no prefixo, a concentração, a frequência de censura e ambiguidade e os resultados por janela. Divergência de dados ou de execução invalida a reprodução e deve ser investigada antes de atribuir mudanças ao mercado. Deterioração econômica exige nova análise independente. O leitor e os experimentos ficam fora do caminho de sinais e sem autorização financeira.

Para reverter, retire apenas o registro e o adaptador da fase 4, seus módulos, testes e a seção de oportunidades no leitor. Preserve o diretório de evidências, recibos e dados históricos, bem como todas as fases anteriores. Nenhum serviço, campanha, posição, conta ou proteção precisa ser reiniciado ou alterado.
