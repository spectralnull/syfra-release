# Mineração paramétrica e OCC EMA V1

[Documentação](../README.md#referência) · Referência

Entrega local de 13/12/2026. A infraestrutura compartilhada está no Syfra e no worker zustmme. A primeira integração operacional declarada é a OCC EMA V1 da QuantInsight, no destino Paper. [Campanhas antigas sem `mining`](occ-ema-v1.md) mantêm a prioridade do primeiro período solicitado. [Stop and Reverse](stop-and-reverse.md) continua usando política 1.1.0 e contabilidade 1.0.0. Nenhuma campanha existente precisa ser migrada.

## Exemplo de prévia no /pesquisa

Use uma carteira Paper. A prévia exige uma confirmação explícita para iniciar. O teste deste texto parou na prévia, com interpretação MCP simulada, validação do perfil, preparo do modelo e compilação reais.

```text
/pesquisa Execute Full Mining com OCC EMA V1 da QuantInsight via QI_OCC_EMA do AlgoMaker. Use somente cruzamentos das EMAs de abertura e fechamento nos candles LAST fechados de 15m dos perpétuos cripto USDT Bybit Linear. Pesquise de 100 a 1200 inclusive, passo 25, incluindo também 726. Use Stop and Reverse LONG e SHORT sem piramidagem ou saída por tempo. Use 100 USDT por backtest independente, 1x e reinvestimento do patrimônio disponível após custos. Use 180 dias anteriores ao OOS para pesquisa, com treino inicial de 90 dias e três validações cronológicas de 30 dias em janela expansiva. Acrescente o aquecimento necessário. Verifique estabilidade paramétrica, custos, atraso e Monte Carlo. Selecione no máximo uma EMA por contrato e congele antes dos últimos 90 dias UTC completos. Aprove somente se PF líquido > 1,20 e drawdown máximo < 10% após taxas, slippage e funding da Bybit. Use quatro workers e exclusivamente Paper. Mostre o plano efetivo, os limites de robustez e o orçamento antes de iniciar.
```

A grade inclusiva tem 45 valores alinhados ao passo e mais 726. O teto confirmado de 510 contratos comporta 23.460 pares, 70.380 treinos, 70.380 validações, 211.140 estresses e até 510 avaliações finais. São até 4.692.000 simulações compostas e, se disponível, a mesma quantidade de simulações aditivas. O catálogo efetivo pode ser menor. Se ultrapassar o teto, o Factory interrompe a admissão e exige revisão do orçamento. Os quatro workers paralelizam contratos. A campanha integral e seu tempo de execução não foram medidos.

Para o relógio de teste com término exclusivo em 01/01/2026 UTC, a formação vai de 06/04 a 03/10/2025 e o OOS de 03/10 a 01/01/2026. Antes da formação são necessárias mais 6.000 barras de 15 minutos. A prévia de cada pedido usa o próprio corte, exibe grade, custos, limites, carteira e hash do modelo.

## Modalidades

| Pedido | Procedimento | Destino |
|---|---|---|
| Backtest | Uma configuração ou lista, diretamente na janela de teste | Diagnóstico por configuração |
| Optimization ou Otimização | Grade com pelo menos duas configurações, validação interna e teste final separado da vencedora | Diagnóstico |
| Robustness ou Robustez | Uma configuração fixa, validações internas, estresses e Monte Carlo, sem recalibração nem uso do OOS | Diagnóstico |
| Full Mining ou Mineração completa | Otimização, vizinhança, estresses, Monte Carlo, congelamento e OOS | No máximo uma configuração por contrato pode ficar elegível para o Monitor Paper |

O contrato `parametric@1` de `zustmme/parametric.py` publica parâmetros inteiros, limites, restrições entre eixos, entradas, aquecimento, execução, modalidades e padrões da hipótese. Aceita valor, lista ou objeto como `{"min":100,"max":1200,"step":25,"extra":[726]}`. O passo precisa alcançar o máximo. A ordenação canônica remove duplicatas e independe da ordem informada. A grade cartesiana tem limite de 2.000 pontos por contrato. A estratégia fornece seu adaptador de sinais e livro. O avaliador `factory/mining.py` recebe funções de avaliação por janela e cenário. O teste com dois eixos ordenados exercita grade e seleção comuns. Sweep, MSS e SMA mantêm seus fluxos. A integração de outros produtores requer a publicação e os testes do adaptador. OCC V2 fica fora deste escopo.

## O que o AlgoMaker executou

O [inventário local](../validacao/evidencias/occ-mining-motor.json) distingue disponibilidade e licença. Na consulta, os sete módulos estavam importáveis e habilitados, com painel ativo e mineração permitida. O campo `job` pertence à inspeção estática. Os ensaios executados estão no [laboratório isolado](../validacao/evidencias/occ-mining-lab.json), com 3.840 candles sintéticos, EMA 10 e semente 127. A instalação permaneceu intacta.

| Etapa | Verificação e executor na campanha |
|---|---|
| Sinais | AlgoMaker 0.0.219 registra QI_OCC_EMA em cada processo e usa `compute_indicators`. QuantInsight fornece os pulsos e IDs canônicos. |
| Backtest | A chamada nativa registrou uma operação. A divergência da reversão com a referência de cinco execuções impede usar esse livro para aprovar. O Factory executa as duas pernas e aplica `campaign_screen`. |
| Optimizer | A grade nativa de teste salvou zero resultados, com fitness ausente. Sem avaliador externo fiel comprovado, a busca usa `Factory.grid`. |
| Walk-forward | A chamada nativa devolveu três fatias ancoradas, sem otimização. `Factory.expanding` compara os mesmos períodos com o livro de reversões. |
| Robustness | O teste nativo reportou zero sobreviventes em nove. `Factory.stress` refaz o livro com choques separados. `Factory.adjacent` informa os vizinhos imediatos na grade. |
| Monte Carlo | A simulação nativa por operações recebeu uma operação. A API `mc_from_daily_blocks` aceita deltas externos e é usada como diagnóstico aditivo. `Factory.compound_blocks` recompõe o patrimônio e mede drawdown. |
| Generator e Portfolio | Disponíveis. O gerador acrescentaria regras à tese. A alocação da carteira Paper permanece no Monitor. Nenhum dos dois foi usado na seleção. |

O pedido de exclusividade nativa é recusado. Falta de diagnóstico aditivo é indicada em separado. O recibo distingue executor planejado de evidência produzida por etapa, inclusive quando há reaproveitamento de cache. Uma contagem de zero indica que não há execução demonstrada. O hash do modelo inclui fontes carregadas, caminhos, dependências e perfil.

## Protocolo da hipótese

- LAST fechado de 15 minutos, Bybit Linear USDT, LONG e SHORT, sem piramidagem. Estado do indicador contínuo desde o aquecimento comum de cinco vezes a maior EMA. Cada janela começa com 100 USDT independentes, 1× e sem posição. Aguarda novo pulso, executa na abertura seguinte e marca posição aberta no corte. Nenhuma saída futura volta ao cálculo anterior. Na reversão o fechamento precede a nova entrada com patrimônio recalculado, lote, mínimos, tick, taxas e slippage. Os 100 USDT do exemplo são independentes da margem e das vagas Paper.
- A grade é fixa. Treinos expansivos verificam a amostra e as validações consecutivas medem o desempenho. Para esta hipótese os padrões são ao menos uma operação fechada por treino, três no total das validações e duas janelas positivas. A maior mediana de retorno líquido vence. Desempates usam o menor pior drawdown de validação e o menor período. Pode haver abstenção.
- Vizinhança e concentração dos lucros por janela são informativas. Taxa adicional de 2 bps, slippage adicional de 2 bps e atraso de uma barra são cenários separados. Com `requireStress=true`, cada mediana precisa ser positiva. O padrão é informativo. Taxas de base de 5,5 bps e slippage de 2 bps por perna. O custo de slippage já inclui arredondamento ao tick. Funding com sinal de fluxo para a posição. Usam-se as liquidações registradas com cadências UTC repetidas de 1, 2, 4 ou 8 horas. Lacunas ou mudanças ambíguas tornam a avaliação indisponível. Esse controle não distingue omissões sistemáticas que imitem uma sequência regular.
- Monte Carlo usa 200 trajetórias com reposição em blocos circulares de três dias, semente 127 e percentis 5, 50 e 95. Os retornos líquidos diários de validação são compostos sobre a nova equity. A recomposição não simula novamente lote, tick, liquidez ou drawdown intradiário. O limite inicial de 100% para DD p95 é pouco restritivo. Cada hipótese pode definir amostra, choques e limite próprios antes do teste. Reamostragem não corrige sozinha o viés da busca entre muitas alternativas.
- O plano e o registro de escolha ou abstenção são publicados uma única vez antes do teste final. A seleção só vê dados anteriores ao corte. A vencedora deve passar PF líquido estritamente maior que 1,20 e DD estritamente menor que 10%, sem arredondamento na decisão. Reprovação encerra o contrato. Uma segunda colocada nunca substitui a reprovada no mesmo teste.

## Ensaio com histórico local e motor real

Abra o [recibo completo](../validacao/evidencias/occ-mining-replay.json) no painel **Evidências**. O replay usa apenas páginas públicas arquivadas de LAST, MARK e funding e o catálogo reconciliado local. O motor e o livro são reais. O replay não envolve MCP, rede, campanhas em execução ou ordens. A identificação da campanha é derivada para o teste em diretório temporário.

A cobertura disponível impediu o protocolo de 180 + 90 dias e também um recorte preliminar de 45 + 45 + 30 dias mais aquecimento. Para este ensaio separado, antes de calcular os retornos, foram escolhidos 3.630 candles de aquecimento, 30 dias de treino inicial, três validações de dez dias e 30 dias finais. Formação de 15/09 a 14/11/2026 e OOS de 14/11 a 14/12/2026, com cortes à meia-noite UTC e fim exclusivo. O último corte equivale a 13/12 às 21h em São Paulo. Um worker e três períodos por contrato.

| Contrato | Mediana EMA 100 | Mediana EMA 300 | Mediana EMA 726 | Decisão |
|---|---:|---:|---:|---|
| BTCUSDT | −4,8515% | −6,2294% | +0,3569% | 726 congelada. Reprovou no OOS com 23 operações fechadas, PF 1,181361 e DD 11,072690%. |
| BARDUSDT | −9,4421% | −0,5176% | −9,6177% | Janelas positivas insuficientes. Sem teste final. |
| BTWUSDT | −34,1051% | −26,9748% | −27,6034% | Janelas positivas insuficientes. Sem teste final. |

Foram nove candidatas, dez avaliações de sinal, 27 treinos, 27 validações, 81 estresses e um OOS. Os 136 livros do Factory e as 1.800 trajetórias de cada método de Monte Carlo resultaram em **zero elegíveis Paper**. O BTC teve retornos internos de −0,974%, +0,357% e +6,368%. A mediana caiu a −0,0157% com cada choque de custo isolado e ficou em +0,4550% com atraso. O DD diário p95 simulado foi 8,7832%. No OOS, as taxas somaram 1,95792014 USDT, o slippage 0,71510 USDT e o funding líquido +0,05171513 USDT.

A auditoria posterior das liquidações, separada da seleção, encontrou mudança de quatro para uma hora no BARD em 11/12 às 12h UTC e no BTW em 12/12 às 08h UTC. BTC manteve oito horas. O arquivo contém apenas três contratos escolhidos, com regras de negociação do catálogo reconciliado. Ele não reconstrói o universo ou todas as regras conhecidas em cada instante passado. Os períodos já explorados exigem confirmação futura independente. Este ensaio não demonstra vantagem econômica nem prontidão operacional.

## Reprodução offline

> Para uma nova execução, [confirme a origem do QuantInsight Lite](../validacao/validacao-continua.md#confirmar-a-origem-do-quantinsight-lite). Os resultados registrados abaixo pertencem ao ambiente original. Uma troca de motor ou revisão pode alterar os hashes. Confira a proveniência antes de comparar os resultados.

Referências locais com edições prévias preservadas nos projetos Syfra `105c84c`, zustmme `9540e49` e QuantInsight `0ddacc6`. Python 3.11.18, QuantInsight 0.1.0, pandas 3.1.1 e mm-engine 0.0.219. A partir da raiz do Syfra, com as instalações locais existentes, use os comandos abaixo. O caminho de pacotes extra contém as dependências já disponíveis nesta máquina. O arquivo de origem é acessado somente para leitura.

```sh
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
mkdir -p .state/mining
npm run validate -- plan --base HEAD
npm test
npm run typecheck
npm run validate:matrix
python3 -B packaging/macos/build_zip.py --output .state/mining/candidate.zip
python3 -B packaging/macos/build_zip.py --verify .state/mining/candidate.zip
python3 -B -m validation run --fresh --base HEAD --archive .state/mining/candidate.zip --reference-report a4ade6e65d5cf0b5f2675f900361a51e94987ae50fdeb58bcb37ff4cd163c3a6
python3 -B -m validation.motor --status
python3 -B -m unittest research.tests.test_occ_pipeline research.tests.test_sma_pipeline
export W="$(realpath ../zustmme)" E="$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python" X="$HOME/Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages"
export SYFRA_STRATEGY_RUNTIME_DIR="$W" ALGOMAKER_PYTHON="$E" QI_EXTRA_PACKAGES="$X" PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export PYTHONPATH="$QUANTINSIGHT_ROOT/src:$PWD:$W/factory:$W:$X"
export WARCH="$(realpath ../zustmme/.state/account-runtimes/paper/campaigns/bybit-6e71a01ef70b909d-open_close_cross_ema_15m-v1.0.0-p69abd183e399e5ae3c2969d0)"
export TMPDIR="$PWD/.state/mining"
"$E" -B -m validation.occ_lab > .state/mining/occ-lab.json
"$E" -B -m unittest research.tests.test_mining
"$E" -B -m research.tests.test_mining parallel
"$E" -B -m validation.occ_replay "$WARCH" --reference-model 5e6f78467d1b8b2b8825c18499f93d3b664901fd11608ad128c0c078d8190340 > .state/mining/reproduced.json
cmp docs/validacao/evidencias/occ-mining-replay.json .state/mining/reproduced.json
folder="$(mktemp -d "$TMPDIR/test.XXXXXXXX")"
export SYFRA_CAMPAIGN_SCOPE=paper SYFRA_EXECUTION_DIR="$folder/unused"
"$E" -B -m research.tests.test_mining factory "$folder"
PYTHONPATH="$QUANTINSIGHT_ROOT/src:$W/monitor:$PWD:$W/factory:$W:$X" "$E" -B -m research.tests.test_mining monitor "$folder"
(
  cd "$W" || exit 1
  for sub in factory monitor ops .
  do
    PYTHONPATH="$QUANTINSIGHT_ROOT/src:$W/$sub:$W:$X" "$E" -B -m unittest discover -s "$sub" || exit 1
  done
)
```

A referência de validação vem do registro local anterior à mudança. Em outro ambiente, use uma referência presente no registro e compare a proveniência antes de reutilizar o resultado. O hash do plano deste replay foi `61e1cd68c24f5d5d1241bcb07b7126b102c395308bd6671a45dcdf422a5e284a`. A mudança de caminho de uma dependência também pode mudar o hash.

O ensaio sintético faz a EMA 3 superar a EMA 1, chegar ao Monitor isolado e passar pela recuperação de uma falha entre pernas. A ordem da grade e a alteração exclusiva do OOS mantêm a seleção. A alteração do OOS reprova a vencedora sem repescagem. A mesma entrada repetida em um e quatro processos gerou a mesma evidência, com hash de seleção `45cc24c60a915b85cb7cb22f25b236b2ac69b53c1f25c30646f6a3c62b32cca7`. Os testes cobrem também lacunas, pausa, recuperação do cache e alteração do registro congelado. O teste de transporte MCP usa uma tradução preparada. A interpretação por um agente externo e o comportamento prospectivo ainda não foram observados.

## Operação e reversão

Em **Pesquisa**, abra **Mineração e evidências por contrato** no recibo. Confira o plano e as contagens por etapa. Selecione um contrato e expanda o período para examinar janelas, custos, vizinhos, hashes e motivos. O Factory grava `mining-plan.json`, `selection/<símbolo>.json`, `mining/<símbolo>.json.gz` e os livros em `evidence/` dentro do diretório da campanha. Pausar interrompe o trabalho entre candidatas. A retomada usa o cache da mesma série, plano e parâmetros. O Monitor exige correspondência da seleção salva e preserva o cursor de sinais. O controle geral de serviços continua abrangendo o worker.

Para disponibilizar a nova versão, é preciso carregar juntos o painel e seu gateway, o interpretador de pesquisa, o controlador, o Factory e o Monitor Paper em janela autorizada pelo operador. Confira `parametric_protocol=1` no controlador e no Monitor. A prévia bloqueia serviços ativos incompatíveis. Desligar ou reiniciar pode interromper a gestão local de posições abertas. Nada foi recarregado nesta entrega.

No primeiro uso, confira a igualdade dos hashes do plano, o número de candidatas concluídas, indisponíveis por motivo, estresses executados e a relação entre seleção, OOS e admissão. Trate como regressão qualquer duplicidade por contrato, divergência de EMA, ordem reapresentada, entrada sem confirmação ou tentativa de promover a segunda colocada. Para reverter, interrompa novas admissões na janela autorizada e restaure as versões compatíveis do Syfra e do worker em conjunto. Preserve campanhas, livros, cache, recibos, saldos, cursores, ordens e proteções. Mantenha a gestão das posições existentes por um Monitor compatível até a reconciliação. Nunca converta uma seleção congelada em prioridade da primeira EMA.
