# Inteligência de seleção do Syfra

[Documentação](../README.md#validação) · Validação

**Decisão desta campanha — nenhuma estratégia recomendada.** A estabilidade em três subperíodos teve a maior frequência posterior de resultado líquido positivo. A vantagem sobre o sorteio desapareceu na segunda janela. Nenhuma das 12 métricas cumpriu o critério de evidência exploratória. A média líquida de todas as políticas foi negativa. O estudo mantém intactos os filtros do Factory e as decisões do Monitor.

## Resultados da V6-A

O [protocolo congelado](../../validation/examples/intelligence.json) usa três janelas de formação de até 90 dias com avaliação nos 30 dias seguintes. Os cortes foram em 14 de setembro, 14 de outubro e 13 de novembro de 2026 às 00h UTC. A última avaliação termina em 13 de dezembro, limite exclusivo. São 510 contratos com três modalidades de saída. A unidade é uma estratégia em uma janela, incluindo candidatas que não operaram. Contagens de janelas e modalidades do mesmo contrato representam observações dependentes.

| Política | Proporção positiva | Média líquida em USDT | Diferença média ante o sorteio |
|---|---:|---:|---:|
| Sorteio estratificado, esperança exata | 36,04% | −0,209568 | — |
| Factory congelado | 37,66% | −0,207541 | +0,002028 |
| Estabilidade em três partes | 38,44% | −0,188610 | +0,020958 |
| Menor sensibilidade do prazo de saída | 35,69% | −0,187173 | +0,022396 |
| Combinação com escolha temporal | 34,75% | −0,233618 | −0,024049 |

O controle gerou uma faixa central empírica de 33,10% a 38,92% para a proporção positiva e de −0,274451 a −0,143749 USDT para a média. A faixa descreve os sorteios condicionais neste universo. A incerteza entre regimes de mercado permanece desconhecida.

- **Estabilidade temporal** teve diferenças de +2,80, −0,80 e +5,69 pontos percentuais. A cauda superior bruta foi 5,69% para a proporção positiva e 25,67% para a média líquida. O maior efeito econômico relativo veio da menor sensibilidade, com queda na proporção positiva. A análise de sensibilidade abrangeu 2.950 formações T8 e T16. A seleção de 3R permaneceu a do Factory.
- **Redundância** apareceu nos 15 pares entre PF, expectativa, Sharpe, Sortino, Calmar e Recovery Factor. Cada par teve correlação de postos absoluta de pelo menos 0,85 nas três janelas, entre observações com ambas as métricas. Essa semelhança não demonstra que possam ser substituídas em outra campanha.
- **Deterioração** foi definida aqui como associação com a ocorrência de lucro positiva na primeira janela e nula ou negativa na última. Nenhuma métrica atingiu essa definição. Houve inversão intermediária para estabilidade e PF. A associação favorável de custos relativos menores caiu de +0,0746 para +0,0031. Concentração menor e custos relativos menores mantiveram associação de sinal positivo nas três janelas, com evidência insuficiente para atribuir peso.
- **Regressão** preservou as 4.590 observações, 165 inelegíveis, 1.272 aprovadas e 3.153 reprovadas. Ao retirar somente as 32 sem encerramentos e 15 sem perdas no recorte de PF finito, restam 3.106 reprovadas e a diferença cai para +0,001563 USDT. A fase 2 usa sua sequência original de sorteios, com cauda líquida de 46,25%. A fase 3 usa um gerador por contrato, com cauda de 46,05% e a mesma esperança exata. Essa diferença entre simulações é esperada com 1.000 sorteios.

## Inventário e testes do AlgoMaker

A consulta local do painel e do catálogo do mm-engine 0.0.219 indicou licença ativa, mineração permitida e direito de acesso às sete APIs. A lista MCP de leitura do Syfra continua restrita a `capacidades`, `chip` e `destinos_listar`. O teste usa os handlers Python locais com assinatura `(params, progress)`. A consulta de licença e a execução sintética são verificações separadas. O laboratório não copia chaves nem ativa a licença.

[Laboratório reproduzível](../../validation/native_lab.py) com HOME, cache, banco e configuração descartáveis, um núcleo, sem rede ou subprocessos de mineração. O conjunto artificial contém 4.320 barras horárias contínuas. A chave BTCUSDT identifica apenas a série sintética. A estratégia nasce do vocabulário nativo com semente 12. Os dados comuns são símbolo, origem, categoria, intervalo e limites em milissegundos UTC, precisão OHLC e capital inicial sintético de 1.000. A estratégia de referência foi salva apenas no banco temporário.

| API | Entrada ou dependência | Saída medida | Uso e limite |
|---|---|---|---|
| `backtest.run` | `data`, `strategy_def`, `autofetch=false`, capital e precisão | Cobertura integral. 934, 861 e 738 operações com constante de entrada 65, 70 e 75 | Confere sensibilidade de estratégia nativa. Uma regra externa exige semântica de execução equivalente. |
| `generator.preflight`, `generator.run` | Banco, série em cache, modo aleatório, 10 propostas, semente 135 | Pré-teste permitido. 10 avaliadas, 4 passaram na formação, 1 salva | Descoberta nativa. O parâmetro `workers` isolado não garantiu o limite. O teste confere `workers_efetivos` na configuração temporária. |
| `optimizer.run` | `strategy_id`, `param_specs`, `method=grid`, população 5, uma geração, semente 127 | Resposta com `history=[0.0]`, `saved=0` e `best_fitness=null` | **Pendente**. A resposta não comprova visita aos três valores. O controle variou `entry.right.value` por backtests explícitos. |
| `robustness.run` | Estratégia salva, dados e semente 127 | 9 de 9 cenários sobreviveram no caso artificial | Taxas, derrapagem, operações omitidas, deslocamento e combinação. Esses cenários diferem da perturbação de um prazo de saída. |
| `walkforward.run` | Estratégia salva e `n_splits=3` | 3 divisões ancoradas com fim de formação anterior ao início do teste, `optimize=false` | Valida o relógio da estratégia nativa. A escolha entre políticas de uma população requer o painel do Syfra. |
| `montecarlo.run` | `n_simulations=100`, estratégia salva e semente | Modo `retrades_shuffle` sobre 861 operações | Mede reordenação de operações. Para o teste de seleção, o sorteio precisa incluir as reprovadas. |
| `portfolio.run` | `ids` de dois membros, `start` e `end` explícitos | Dois membros, métricas, correlação e aviso de relógio não declarado | Exige esclarecer fuso ao importar séries. Admissão, saldo compartilhado e ordem de prioridade do Monitor ficam fora deste teste. |

As contagens sintéticas demonstram funcionamento dos contratos. O laboratório mantém o veredito técnico específico pendente enquanto o otimizador não entregar uma solução verificável. O [produtor de formação](../../validation/formation.py) reutiliza efetivamente `mm_engine.backtest.metrics.compute_metrics` no histórico e preserva a contabilidade Paper do worker. Não houve mineração em banco operacional.

## Desenho e limites do experimento

1. **Formação.** O produtor confere hashes de mercado, sinais, congelamentos e registros de treino. Usa o horário de disponibilidade no fechamento, a grade histórica de ticks e preços recortados em intervalos fechados à esquerda e abertos à direita. Reconcilia aprovações, operações, resultado, taxas e funding. Os sinais podem estar em arquivos com datas posteriores, mas apenas eventos e barras do trecho de formação chegam ao simulador. A produção não abre o painel de avaliação.
2. **Métricas.** PF e expectativa usam operações encerradas líquidas. Drawdown usa o percentual máximo do arquivo congelado. Recovery divide a variação líquida pela maior queda absoluta do patrimônio intradiário. Sharpe, Sortino e Calmar usam o motor instalado sobre a curva diária UTC, conservando dias inativos e descartando o dia parcial de listagem. Não se força Calmar quando o motor o omite. Sortino exige duas quedas diárias neste adaptador. Frequência usa encerramentos por dia disponível. Estabilidade conta terços da curva com saldo crescente. Concentração divide o maior módulo de resultado fechado pela soma dos módulos. Custo relativo divide taxas menos funding recebido, com sinal, pela soma dos módulos dos resultados brutos dos fills, incluindo a marcação aberta. Sensibilidade é o maior desvio líquido absoluto ao mudar a duração em uma barra para cada lado. Quanto menor drawdown, concentração, custos ou sensibilidade, melhor a posição na hipótese correspondente. Denominador inexistente gera informação ausente.
3. **Comparação.** Cada estrato conserva janela, saída, capital por vaga de 100 USDT, exposição nominal de 20 USDT, perfil de custos e número de aprovações. Os valores pertencem ao arquivo desta campanha. Cada candidata sem a característica necessária mantém sua decisão do Factory. As demais disputam as vagas restantes. A comparação mede a política completa com esse tratamento de ausências. O sorteio usa todo o estrato elegível. Exposição efetiva, número de operações e tempo em posição podem variar. Os resultados incluem taxa, funding e marcação aberta. Spread, derrapagem e arredondamento já compõem os fills simulados.
4. **Escolha temporal.** Os três parâmetros conservam a fração superior de 50%, 40% ou 60% da expectativa e escolhem o menor drawdown dentro dela. O corte se amplia até preencher as vagas se necessário. A primeira janela começa em 50%. As seguintes escolhem a maior contagem de resultados positivos em janelas anteriores integralmente conhecidas até o corte. O orçamento das alternativas é idêntico. Empates de parâmetros seguem a ordem declarada. Empates entre candidatas usam hash de semente, janela e identidade. As escolhas observadas foram 50%, 40%, 40%. Cada lista é gravada antes da junção com os resultados do respectivo período. A avaliação retrospectiva assume disponibilidade ideal no fim da janela. A interface genérica aceita atrasos de conhecimento.
5. **Capacidade preditiva.** O Syfra calcula Spearman com postos médios por estrato contra resultado líquido e contra o indicador de líquido positivo. Agrega as correlações válidas por janela, ponderadas pelo número de pares, e mantém empates juntos nos quintis. Grupos constantes ficam sem correlação. Os postos são orientados no sentido da hipótese. As proporções são frequências observadas, sem calibração individual.
6. **Multiplicidade.** São 17 alternativas ao sorteio, com 12 métricas, Factory, três combinações e a escolha temporal. Foram registradas 51 avaliações de política por janela e 5.900 perturbações na formação. Para cada política, comparam-se a proporção positiva e a média líquida contra 1.000 sorteios, com prioridades compartilhadas por contrato entre janelas e saídas. A cauda superior inclui empates e correção de uma unidade no numerador e denominador. O teste exploratório exige melhora estrita dos dois desfechos nas três janelas, duas caudas ajustadas por 34 testes abaixo de 5% e, para uma métrica, Spearman positivo com o indicador de lucro em todas as janelas. Os quintis e pares redundantes são diagnósticos descritivos. Os critérios são locais ao protocolo.
7. **Confirmação.** As formações se sobrepõem, o universo é retrospectivo e o orçamento de busca anterior é desconhecido. Os dados da fase 2 já tinham sido examinados. O adaptador recusa reclassificar esses períodos como inéditos. Nenhum período novo foi coletado ou consultado. Uma confirmação precisa de outro registro, candidatos disponíveis à época e decisões congeladas antes de receber os resultados. A observação operacional continua ausente.

## Reprodução local

A execução usa a árvore de desenvolvimento em Linux, o motor local e os mesmos diretórios de worker e QuantInsight usados na fase 2. Todos os comandos abaixo partem da raiz do Syfra. O laboratório roda em ambiente temporário. O código de saída 2 sinaliza a pendência do otimizador, detalhada em `results`. Falha técnica tem código 1.

```sh
mkdir -p .state/validation
python3 -B -m validation.motor --status > .state/validation/motor-fase3.json
python3 -B -m validation run --change validation/examples/native-lab.json --fresh --json > .state/validation/nativo-fase3.json
```

Com os recibos disponíveis, o estudo não precisa reproduzir o motor a cada consulta.

```sh
python3 -B -m validation run --change validation/examples/intelligence.json --fresh --json > .state/validation/selecao-fase3.json
python3 -B -m validation.intelligence_report --verify > .state/validation/inteligencia-selecao.md
```

O segundo comando localiza o último estudo concluído. Use `--report ID` para conferir uma execução específica. A conferência valida o protocolo e os hashes, reabre o painel e as quatro partições e recalcula escolhas, controles, associações e resultados. O histórico imutável, os recibos e as listas selecionadas ficam em `.state/validation/v1`. Os JSON de conveniência podem ser gerados novamente.

Se os recibos estiverem ausentes, reconstrua-os a partir da exportação local em `.state/validacao-v6` e repita os dois comandos anteriores.

```sh
python3 -B -m validation run --change validation/examples/historical.json --fresh
python3 -B -m validation.formation > .state/validation/formacao-fase3.json
```

O primeiro comando materializa o painel histórico da fase 2. O segundo usa quatro processos isolados com limite individual de 2 GiB de memória virtual, 1.200 segundos de CPU, uma thread de BLAS e arquivos temporários limitados a 32 MiB. O recibo de formação contém a versão do motor, o resumo dos arquivos do produtor, os hashes da receita e das partições. A referência local é `93ba9b18dc13f61fed4be3f118cc2796b6e16d2626346773fc3e63853d9edeef`. O conteúdo lógico do painel é `c3a414a166ac2f69ef09355327378374fc5bff92eef9adcb1ffac67c3f641c49`. A entrada da fase 3 fixa também o hash dos bytes comprimidos. Uma alteração de fonte ou serialização exige conferir as diferenças antes de registrar outra revisão. O produtor não substitui uma evidência antiga.

## Contrato para outras estratégias

O [núcleo estatístico](../../validation/intelligence.py) recebe `investigate(cards, labels, protocol, write)`. O [adaptador da V6-A](../../validation/selection_checks.py) traduz o material local. O teste [com regras externas](../../validation/tests/test_intelligence.py) demonstra o contrato sem importar contribuições de indicadores ou do motor. Para outra origem, produza as mesmas duas estruturas e registre a nova hipótese no planejador. Não há importação automática de bancos ou contas em produção.

| Estrutura | Conteúdo mínimo |
|---|---|
| `cards` | Uma linha por `(window, strategy)`, com `contract` estável para agrupar repetições, `start`, `available`, `end`, `approved` booleano, atributos de estratificação e mapa `metrics` conhecido no corte. A estratégia identifica também a variante. |
| `labels` | Mapa separado pela mesma chave, com `start` igual ao corte, `end`, `known` e `gross`, `fees`, `funding`, `net`, `closed`, `mark`, `trades` e `opened`. Valores econômicos na mesma unidade e relógios na mesma escala. |
| Protocolo | Janelas ordenadas, lista de estratos iniciada por `window`, sentidos das métricas, grade de combinações e orçamento estatístico prévio. O adaptador histórico aceita somente a hipótese registrada. |
| `write` | Recebe política, estrato, corte, vagas e identidades selecionadas. Os hashes das escolhas, as tentativas e os períodos usados para escolher o parâmetro constam do relatório. |

Um contrato deve aparecer no máximo uma vez dentro de cada estrato. Para múltiplas variantes simultâneas, identifique a variante no estrato ou declare outro desenho de agrupamento. Um produtor nativo pode preencher os cartões a partir de curvas e operações do AlgoMaker. Um produtor externo precisa explicitar origem, exposições, condições de execução e o instante em que os dados estavam disponíveis. A elegibilidade deve estar congelada antes da avaliação. Resultado posterior ausente impede a conclusão. O protocolo deste estudo mantém as hipóteses separadas e não cria um score de aprovação.

## Preservação e reversão

A equipe de pesquisa deve conferir a cobertura, a reconciliação e os hashes em cada exportação. Ao fechar uma nova janela, pode comparar proporções positivas, resultado líquido, custos, concentração e associações com o protocolo congelado. Um erro de relógio ou cobertura invalida a medição correspondente. Mudanças de distribuição e perda de efeito exigem revisão separada. O responsável operacional decide qualquer intervenção em outro fluxo. Não foi instalado serviço, agendamento ou alteração da campanha.

Para verificar regressões, rode `npm test`, `npm run typecheck`, `npm run validate:matrix` e `python3 -B -m validation run --base HEAD --fresh`. Para reverter a extensão, retire os módulos, exemplos e registros da fase 3 e restaure as alterações correspondentes em `checks.py`, `child.py`, `runner.py`, `registry.json` e `sweep_archive.py` a partir da referência `ae85dd2`. Preserve os recibos locais. Nenhum passo de reversão exige reiniciar um serviço, mudar contas ou fechar posições.
