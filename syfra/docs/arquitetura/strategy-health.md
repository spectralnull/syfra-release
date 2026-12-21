# Strategy Health v1 · 14/12/2026

[Documentação](../README.md#arquitetura) · Arquitetura

[Fontes](#origem-e-limites-de-comparação) · [Conciliação](#persistência-em-reconciliações) · [Política](#política-e-ciclo-de-vida) · [Reversão](#ativação-e-reversão) · [Observe e Shadow](#observe-isolado-e-shadow-portfolio--p1)

## Escopo e reprodução

O Monitor Paper e o ciclo de conciliação Live publicam a saúde no próprio SQLite. O processamento independe do navegador. O contrato é comum a qualquer aprovação do Factory com identidade, símbolo e referência congelada e a seus lotes conciliados. O suporte a uma família para observação não habilita sua execução numa exchange. O checkpoint nativo independe do serviço opcional de evidências. Veja a [implantação do P1](../validacao/strategy-health-p1.md).

No terminal integrado, escolha o destino em Settings e abra **Alt+5 → Strategy → Health**. Confira a campanha, o modo, a revisão e a hora UTC antes de interpretar o diagnóstico. A busca aceita contrato, estratégia, versão, campanha e motivo. Use Tab e Enter para selecionar uma linha. A amostra local alterna campanha inteira, últimos dias e últimos encerramentos desde a ativação ou última retomada. O P&L da campanha e o drawdown financeiro sobrevivem à retomada. Os filtros de período e do gráfico não escrevem política. O botão de Health no Monitor de Research abre a mesma janela. O seletor de conta da topbar é a única escolha de carteira.

Observe é o padrão sem autorização. *Suggested hold* descreve a ação proposta. *Blocked* representa o veto do módulo de admissão em modo aplicado. *No veto* ainda exige elegibilidade e autorização independentes do executor. Um checkpoint ausente ou antigo exige investigação. Em Risk → Limits, confira o consumo e os motivos de bloqueio. Em Financial → Trading History, confira a contribuição dos fechamentos no período. No Ranking, clique no estado para investigar ou marque várias linhas para o gráfico. As camadas Real ou Paper correspondem ao destino ativo. Shadow mostra sinais hipotéticos e saídas quando conhecidas. Export evidence gera um JSON de leitura aceito por Evidências. A campanha e os identificadores de estratégia permanecem no relatório. A identidade do operador e os recibos são representados por hashes. Não publique o arquivo sem revisar seu conteúdo.

[Mosaico Health](../preview/strategy-health.png) · [Strategy Chart com Shadow](../preview/strategy-shadow.png). As duas imagens usam fixtures. A marcação de uma hipótese não implica que tenha ocorrido uma execução.

## Origem e limites de comparação

- A revisão inicial do Syfra foi `e5227f5` e a do worker `cee9e02`. Durante o trabalho o HEAD avançou para `567146d` e `f58da03`, respectivamente, incluindo parte da integração. A validação considera os arquivos sem commit e os hashes das fontes externas. As configurações privadas ficam excluídas.
- `execution/strategy_health.py` usa o identificador da carteira ou o hash de destino, ambiente, conta e vínculo de exchange. A referência incorpora campanha, variante, símbolos, perfil, parâmetros e modelo. A primeira observação congela os campos disponibilizados pelo Factory. Para uma campanha anterior à implantação esta é uma fotografia da primeira leitura disponível. Uma mudança de modelo com a mesma chave lógica deixa a atribuição ambígua e requer revisão. As aprovações originais permanecem intactas.
- `execution/engine.py`, `execution/monitor_chase.py` e `../zustmme/monitor/paper.py` consultam o mesmo módulo. O worker procura o checkout irmão syfra, como na distribuição. Valide os hashes da instalação antes de promover os processos. Um worker legado sem integração não produz evidência de saúde. O executor mantém suas verificações anteriores de alocação, assinatura, exposição, elegibilidade e prazo.
- `linked_positions` vincula ordens, fills e saídas externas por ID. Uma parcial muda a quantidade e o realizado contabilizado da posição ainda aberta. O resultado integral entra uma única vez nas estatísticas ao encerrar o lote. O Paper lê a chave de abertura, os custos já lançados e as pendências de funding. O funding sem vínculo individual seguro continua na conta e pode tornar o líquido indisponível. O valor em aberto é marcado sobre a quantidade remanescente. O DD individual usa USDT da curva líquida de fechamentos. O capital total da conta não é o denominador individual.
- **Trading History** calcula encerramentos por período. **Health** usa a campanha e a ativação estatística. A comparação em Observe exige o mesmo recibo, campanha, estratégia e símbolo, proposta anterior à abertura, origem Monitor e resultado integral conhecido. Perdas evitáveis e lucros sacrificados são somas brutas de resultados líquidos por sinal sob fills fixos. O recorte de detalhe limita-se às 500 últimas decisões da carteira e aos fechamentos carregados no período. Não testa concorrência por capital, novas oportunidades ou vantagem econômica.
- O pico e a perda diária da carteira usam equity menos fluxo externo acumulado comprovado. A base diária é a primeira observação válida do dia UTC. Em Live o snapshot atual não fornece um extrato de transferências. As medidas dependentes de fluxo ficam N/A. Em Paper presume-se carteira de capital inicial sem transferências durante o ciclo. Uma mudança de carteira muda o escopo. A exposição usa cada posição da venue uma vez. A correlação em Market usa 30 retornos diários completos e consecutivos, mesmo fechamento UTC que BTC, variância positiva de ambos. Em Market → Bias, as faixas de correlação com BTC usam ±0,70 para descrição, sem efeito na admissão. Os grupos usam nocional de posições abertas e incluem a parcela sem histórico. O spread corrente exige bid e ask do mesmo ticker. Não há estimativa sintética de liquidez BingX.
- A diferença de entrada é a razão entre o preço médio de execução e o sinal menos um, vezes 10 mil e o sinal da direção (+1 long, −1 short). Positivo significa preço pior, incluindo a diferença entre venues. O valor já está no resultado observado. Não se deduz novamente como custo. O atraso adicional vai da avaliação ao primeiro fill. Exige recibo único. Livros históricos ausentes impedem isolar o slippage puro. O monitor de Research conta diagnósticos e vetos, sem afirmar que uma conta está armada.
- O cache persiste o cursor, a amostra e só os lotes abertos necessários para remarcar o saldo. Uma mudança de contagem, perfil ou revisão força recomposição. Uma correção que preserva os contadores pode exigir o próximo checkpoint. O primeiro carregamento ou uma alteração material ainda percorre o histórico no ciclo do worker. A consulta de admissão não refaz o histórico. Nunca usar uma decisão recalculada como prova do que era conhecido na abertura.

## Persistência em reconciliações

Na revisão `c08a15b`, duas perdas recebidas juntas podiam gerar apenas uma avaliação desfavorável. Uma janela favorável intermediária também podia passar despercebida. O protocolo de persistência 2 ordena os encerramentos deduplicados por instante UTC e ID estável. Para cada encerramento novo, usa só as operações já fechadas até aquele ponto. Cada janela com amostra suficiente e líquido completo soma uma ocorrência se houver qualquer violação estatística ou zera a sequência se estiver regular. Uma janela incompleta não avança a contagem. Os limites financeiros continuam sendo verificados no snapshot conciliado, inclusive na primeira operação.

A primeira janela que alcança a persistência fica registrada em `persistenceHit`, com instante de fechamento, ordinal na campanha, PF e motivos. Uma janela posterior favorável pode zerar `strikes` e a suspensão permanece até revisão. Na trilha de eventos, `time` registra quando a reconciliação conheceu o resultado. Não se simulam bloqueios, ordens ou transições operacionais no passado. A equivalência é da decisão estatística sobre o mesmo histórico, sob as mesmas regras e após o mesmo corte de retomada. Não é possível reconstruir margem, exposição ou marcações intermediárias sem seus snapshots.

O cursor confere o histórico já processado antes de continuar a sequência. Correções de custos e inserções tardias exigem recalcular as janelas quando chegam ao avaliador. Um veto existente permanece preservado. Quando os critérios estatísticos mudam, a nova sequência considera fechamentos posteriores ao último checkpoint da estratégia. Alterar só um limite financeiro não duplica a contagem. Após uma retomada explícita, a amostra estatística volta a começar com fechamentos posteriores à retomada.

Na primeira leitura da nova versão, o worker descarta o cache anterior de cálculo, relê o livro e pode reconhecer uma violação antes omitida. Em Observe ela continua sendo apenas uma sugestão. Nenhuma mudança de política, modo ou esquema SQLite é necessária. Para conferir, use a fixture de resultados +3, −1, −4 e −5 USDT com janela 3, mínimo 2, PF mínimo 1 e persistência 2. O quarto fechamento deve produzir Suspended com duas ocorrências tanto em lote quanto individualmente. O teste também verifica o caso em que duas operações lucrativas chegam no fim do lote.

```sh
python3 -B -m unittest execution.tests.test_strategy_health
python3 -B -m validation.health_benchmark
```

Após a integração, acompanhe o primeiro cálculo, os motivos e a idade da conciliação. Compare a contagem após reconexão com o mesmo histórico ordenado. Se houver divergência, interrompa a promoção e siga a reversão abaixo, preservando eventos, cursores, proteções e suspensões.

## Política e ciclo de vida

Todos os instantes são UTC em milissegundos. A versão inicial de observação usa 30 fechamentos, últimos 30 dias, PF mínimo 1, persistência de dois novos fechamentos distintos, cadência estatística de 600 s e validade do dado de 90 s. São hipóteses para observação. Nenhum limite financeiro está implícito. Exemplo exclusivamente sintético para testes de carteira descartável:

```json
{"mode":"paper","loss":5,"drawdown":8,"campaignLoss":12,"walletLoss":20,"dailyLoss":10,"walletDD":15,"gross":500,"includeOpen":true,"window":3,"minTrades":2,"minPF":1,"persistence":2,"waitMs":86400000,"recoveryTrades":3,"recoveryPF":1.2}
```

| Regra | Unidade, condição e fonte | Recuperação |
|---|---|---|
| loss, campaignLoss | Perda ≥ teto em USDT do resultado atribuído, incluindo o aberto se includeOpen | Imediata desde a primeira operação. Veto individual persistente ou trava da campanha |
| drawdown | DD atual ≥ teto em USDT da curva fechada da estratégia | Revalidação e revisão explícita |
| walletLoss, walletDD, dailyLoss | Queda ≥ teto em USDT desde base inicial, pico e corte diário, com fluxos | Trava global até reconciliação limpa e release-portfolio |
| gross | Nocional ≥ teto em USDT na conciliação ou projeção disponível na reserva | Revisar margem e exposição. Dimensionamento Paper sem projeção segura impede aplicação desta regra |
| maxAgeMs, validUntil | Idade maior que o máximo, tempo negativo, ou validade absoluta atingida | Dado válido e política vigente. N/A financeiro em regra configurada impede admissões |
| minPF, minExpectancy, minAdherence | Valor abaixo do mínimo, respectivamente razão, USDT por trade e percentual de aderência compatível | Persistência em novos encerramentos. Aderência sem fonte fica indisponível |
| maxStreak, maxCost | Sequência de perdas ou soma das taxas em USDT ≥ limite na amostra recente | Persistência e revisão |
| revalidate, remine | Janela inédita, prioridade e orçamento positivos, identidade e protocolo congelados | Jobs separados. Sem publicação, mineração ou troca de campanha automática |

A prioridade é preservar vetos financeiros, de qualidade crítica, manuais e globais. Os motivos se acumulam. Uma nova leitura do mesmo encerramento não avança a persistência. Aposentadoria mantém a suspensão até a drenagem. Não há fechamento emergencial. O vencedor original é verificado antes de consumir a entrada, na reserva e antes do despacho. Não há transferência de sinal para o segundo colocado. Um pedido já enviado pode preencher depois da suspensão. Stops, cancelamentos do fluxo original, saídas temporais, reduções e conciliação continuam. Em reversões o callback de admissão controla apenas a nova perna após confirmação da anterior.

O Shadow persiste sinais sem criar ordens. A simulação de origem usa o preço de referência e a marca exata do horizonte temporal quando disponibilizados pelo produtor, sizing fixo, slippage e custos. O valor anterior ao funding não conta para retorno. O adaptador interno `settle_simulation` recebe replays separados de destino com vínculo explícito, quantidades, preços, tempos, taxas, funding e referência de evidência. Sem replay completo o retorno fica pendente. A versão atual não gera livros históricos de destino, não simula automaticamente saídas condicionais ou variantes alternativas e não agenda mineração. Nenhum sinal bloqueado vira fill.

## Compatibilidade com AlgoMaker

O inventário oficial local `python3 -B -m validation.motor --status` confirmou licença ativa e motor 0.0.219. A referência de distribuição também é 0.0.219. O teste no Python do motor usa somente dados sintéticos, `checkpoint_do_run` e `veredito_do_setup`. O catálogo e as assinaturas foram inspecionados offline. Não se executa o laço do Vigia.

| Capacidade | Resultado |
|---|---|
| vigia_checkpoint | Entrada strategies de exec.status com travas.dd_p95_pct, travas.aderencia_min_pct, travas.min_trades_julgar, dd_pct positivo, adherence_pct, trades_real e valido_ate. A igualdade no DD aciona pausar. Aderência abaixo do piso com amostra suficiente aciona reminerar. Validade vencida indica revalidar. A linha vazia retorna ok com notas. O Syfra mantém aquecimento nesse caso |
| exec.status, pause_member, resume_member, retire_member, risk_status | Pertencem ao runner nativo. Não há equivalência comprovada de run_id, lote, autorização ou redução. Nenhum desses RPCs é usado para operar. O risco usa a conciliação Syfra. Não se confirmou um contrato independente risk_snapshot para os ledgers Syfra |
| drift_analyzer | compute_live_metrics depende da base, comentário e conta do Monitor nativo. Não há mapeamento MT5 para recibos BingX ou Bybit |
| WhatIf | O RPC refaz o backtest por strategy_id. Reutiliza-se Factory.closed_net whatif@1 sobre encerramentos líquidos, retirando a melhor operação para diagnóstico |
| Monte Carlo | O motor oferece mc_from_daily_blocks. Só seria comparável com capital, sizing, fonte, custos e horizonte iguais. Não se fabricam bandas |

## Ativação e reversão

1. Validar em ambiente descartável com os comandos abaixo. Instalar os dois checkouts em conjunto só em uma entrega operacional autorizada. Não houve reinício, ativação ou coleta de conta nesta validação.
2. Para perfis legados o primeiro ciclo integrado inicia Observe e cria tabelas aditivas health_* no ledger. Conferir versão do worker, campanha, vínculo da conta, idade do snapshot, erros e tempo de decisão. Não interpretar histórico anterior à implantação como decisão prospectiva.
3. A aplicação é exclusivamente interna ao servidor. `control` verifica destino, chave específica Paper ou Live, assinatura HMAC-SHA256 da representação canônica, operador, escopo, campanha, expiração de até cinco minutos e próxima revisão. Use os testes como exemplo em banco temporário. Não existe endpoint público de gravação. Uma assinatura Paper não vale para Live. Em Live o bloqueio de despacho é compartilhado com o executor. A configuração não arma a conta. A exposição e as proteções devem ser verificadas separadamente antes de qualquer implantação. Não há provisionamento de chaves ou ativação nesta entrega.
4. Uma retomada exige aprovação manual vinculada à identidade, evidência posterior completa, espera, amostra, PF e líquido positivos, ausência de travas e checkpoint válido. Sinais anteriores ou iguais à retomada são recusados. Os resultados prospectivos do destino só podem substituir motivos estatísticos se passarem pelos critérios de recuperação e de desempenho. Limites financeiros e bloqueios globais permanecem. A revisão de política invalida a comparação se o protocolo mudar. A fila não concede autorização.
5. Para reverter a visualização restaure apenas o frontend revisado. Preserve o worker responsável por posições, carteira, ordens, proteções, tabelas health_*, cursores e relatórios. Antes de voltar a um executor antigo sem o novo veto, concilie pendências e mantenha novas admissões desarmadas sob responsabilidade operacional. Não apague tabelas nem mude automaticamente para Observe se há suspensão aplicada.

## Testes e implantação gradual

```sh
npm run validate -- plan --base HEAD
python3 -B -m validation.motor --status
python3 -B -m unittest discover -s execution/tests
python3 -B -m validation.health_benchmark
npm test
npm run build
npm run test:system-browser
npm run validate:matrix
python3 -B -m validation run --base e5227f5 --archive CAMINHO_DO_ZIP_TEMPORARIO
```

O teste de navegador aceita PLAYWRIGHT_MODULE e CHROME_PATH. O benchmark cria SQLite temporário e mede 10 mil fechamentos em 100 estratégias, 200 atualizações sem alteração e 2 mil consultas sem I/O de venue. O tracemalloc cobre alocações Python durante o trecho aquecido. O adaptador position-policy repete a seleção OCC com nova perna permitida e com suspensão antes da reversão. A validação inclui o worker e o Vigia por meio do verificador health-runtime no ambiente do motor. O ensaio não comprova a prontidão Live. Para avaliar efeito econômico, pré-registre política, horizonte, frequência, custos, capital, limites, comparador e amostra futura. Compare oportunidades iguais em ledgers isolados, monitore rejeições, tempo suspenso, perdas evitadas, lucros perdidos, DD, exposição e expectativa. Verifique cobertura e deriva em cada checkpoint e interrompa a promoção em caso de divergência de atribuição, política, proteção ou latência.

## Aceite do prompt

PASS verifica o comportamento descrito em simulação. BLOCKED identifica entrada de teste ou evidência ausente. FAIL indica um efeito reproduzido que permaneceu incorreto.

| Nº | Resultado | Verificação e alcance |
|---|---|---|
| 1 | PASS | Aprovação sem trades, PF indisponível e dados incompletos em aquecimento ou observação. |
| 2 | PASS | Primeira posição simulada atingiu o limite inclusivo de 2 USDT com −1,90 em aberto e −0,10 já lançado. |
| 3 | PASS | −4,9999, −5, −5,0001 e recuperação de preço com limite 5. Persistência estatística conta encerramentos distintos. |
| 4 | PASS | Observe preservou decisões. Paper aplicou veto seletivo. Separação por conta, campanha, variante, carteira e destino. |
| 5 | PASS | Bybit simulada manteve stop e alvo até saída nativa. BingX simulada preservou prazo T16 após parcial tardia. Dois fills externos geraram um encerramento, inclusive após reinício. |
| 6 | PASS | Repetição da mesma seleção OCC no adaptador position-policy. A reversão autorizou a redução e impediu a nova perna após suspensão. T8 não recebeu o resultado do T16. |
| 7 | PASS | Fluxos positivos e negativos sintéticos, limiares simultâneos, virada UTC, funding tardio e dados vencidos. A ausência de extrato real deixa DD Live em N/A. |
| 8 | PASS | Queda simulada na fronteira de despacho, reabertura, repetição e dois workers com conexões diferentes no mesmo ledger. Revisões concorrentes tiveram um vencedor. Ensaio sem falha física de disco. |
| 9 | PASS | Shadow isolado, duplicação de pedido de revalidação, rejeição de retorno sem evidência, replay de destino com custos, espera, retorno manual e sinal antigo recusado. |
| 10 | PASS | Aprovação com definição inédita, OCC e Sweep pelo mesmo contrato. Oito cenários pareados do executor mostram paridade em Observe. Não há prova para cada produtor futuro. |
| 11 | PASS | veredito_do_setup e checkpoint_do_run com trava exata, amostra, validade e aderência. Sem entradas, ok com notas no nativo e Warming up no Syfra. Nenhum RPC de alteração. |
| 12 | PASS | Alt+5, foco, teclado, 390 px, mosaico de quatro janelas, recarga após Float, Research → Monitor → Health, exportação e reabertura de JSON, filtros e camadas, falha/retomada e troca de contas. |

## Evidência de 14/12/2026

A matriz comum demonstrou 20 de 20 contratos sintéticos. O relatório da matriz foi `fb2265ed022e584ef7191c951cc85d9b052dcfae2306a081160d1f926e40e5b1`. A primeira validação técnica aprovada do ZIP foi `12e54904ec97a158efabd284750dc116c6b3d334ff2651e9071159d56fc5f79c`. Houve uma correção posterior no fechamento de conexões do próprio teste e atualização desta nota. O relatório mais recente pode ser conferido em Evidências. Aquele ZIP temporário continha 701 arquivos. A distribuição não foi instalada. A suíte de execução percorreu 523 casos e o teste de concorrência de dois workers também rodou na suíte específica de 18 casos. Os conjuntos se sobrepõem. O Monitor passou nos 85 testes. Research passou em 208 e pulou 16 condicionais. Diagnósticos passaram nos 33. npm test passou em 70 verificações Python, 412 Vitest e 7 do gateway.

O benchmark local de SQLite Paper com 10 mil fechamentos e 100 estratégias mediu 232,93 ms na primeira leitura. O p95 foi 486,63 µs nas 200 atualizações sem alteração e 91,31 µs nas 2 mil consultas ao veto sem escrita. Pico incremental de 54.670 bytes em tracemalloc no trecho aquecido. No Chrome 159, com 10 mil trades e 30 mil eventos, o primeiro desenho levou 15,9 ms. A navegação atingiu 60,98 quadros por segundo com intervalo p95 de 17,2 ms. Não houve redesenho em repouso. O heap JS cresceu 218.884 bytes após dez ciclos. São medições locais curtas. A latência de rede, o consumo total do processo e a presença de vazamento de longo prazo não foram medidos.

Permanecem BLOCKED a validação quantitativa por pares de versões efetivas em screen, native-coverage e selection, e a preservação operacional sem observações prospectivas. Oito casos sintéticos de paridade de Observe não cobrem essas lacunas. Não há hipótese de retorno testada ou autorização financeira.

## Observe isolado e Shadow Portfolio · P1

Em **5:system → Strategy → Health**, expanda **Shadow Portfolio**. O painel distingue a data da assinatura, o início da observação local, a última amostra e o relógio da conciliação. O registro de recusas separa spread de profundidade. N/A mantém a comparação inconclusiva. A existência de um histórico de decisões não garante que exista um livro de ofertas para simular outro tamanho de ordem.

### Observação sem reiniciar o executor

O modo nativo continua no ciclo de conciliação. Em uma instalação anterior à integração, o processo local opcional `execution.observe` abre o ledger e a fila de sinais em modo somente leitura. O operador autoriza o vínculo exato antes de executar. O parâmetro `--binding` é o digest produzido por `execution.observe.binding(live, account)` para o caminho resolvido, a identidade da exchange e a campanha. Ele evita seguir automaticamente outra campanha, inclusive quando o apelido permanece igual. O coletor escreve apenas bancos e marcadores privados por vínculo em `.state/strategy-observe/`, com diretório 0700 e arquivo 0600. Não precisa de credencial da exchange.

```sh
python3 -B -m execution.observe --runtime "$RUNTIME" --live "$LIVE" --target "$SCOPE" --binding "$BINDING" --watch
```

Sem `--watch`, coleta apenas uma vez. Com essa opção, verifica o controle geral e o heartbeat em ciclos de dois segundos quando saudável. Desligar ou reiniciar pausa a coleta. O processo aguarda a volta dos serviços e uma nova conciliação válida. O encerramento da sessão encerra a coleta local. Uma troca de vínculo encerra o observador. A chegada do Health nativo encerra apenas a produção local dos checkpoints. O serviço pode continuar registrando as evidências do experimento. O painel dá prioridade ao estado nativo e deixa explícita uma amostra antiga. Nenhuma regra de negócio do executor consulta o arquivo isolado.

A amostra inicial recompõe os fechamentos anteriores para manter o aquecimento e a persistência P0. Os votos prospectivos começam no cursor da ativação. Cada recibo posterior é cruzado com a sequência e a identidade da decisão. Só se atribui uma proposta quando a amostra anterior era conhecida e recente. O coletor usa a hora de disponibilidade do sinal como relógio da hipótese. O registro não prova que o executor consultou o Health no envio. Lacunas ou identidades incertas ficam fora dos votos. O relatório conserva contagens de falha e de cobertura. O modo é Observe, com 30 fechamentos mínimos, janela de 30, PF mínimo 1, duas violações, checkpoint de 600 s e idade máxima de 90 s. Nenhum parâmetro foi calibrado.

### Comparação

As duas carteiras são simulações independentes. A hipótese é que aplicar a elegibilidade do Health aumenta a equity líquida e reduz o drawdown máximo percentual sob as mesmas oportunidades, preços disponíveis, limites, ordem de chegada, capital e custos. A diferença é B menos A. A unidade é a carteira, com drawdown amostrado nos eventos de preço, execução e funding. Também se exibem vagas adicionais ocupadas, perdas evitadas e ganhos sacrificados por vetos diretos. Esses dois últimos valores não incluem os efeitos indiretos do reinvestimento.

- No Live, a reconstrução parte da assinatura disponível, que pode começar depois da campanha. O comparador usa o orçamento do Monitor como capital simulado, a política de vagas e teto da conta na consulta, e a seleção original por recibo de `engine.eligible`. A carteira B avalia os próprios fechamentos em ordem de conhecimento com os critérios estatísticos padrão, sem reativação automática. É uma reconstrução condicional aos termos atuais. Não são as propostas prospectivas. Sem versões históricas completas, mudanças de alocação invalidam a interpretação econômica.
- No Paper, a comparação parte das propostas observadas a cada sinal com capital inicial documentado e vagas conhecidas. Um ledger legado sem a configuração necessária resulta em N/A. Há um único contrato ocupado por símbolo em cada simulação. O modelo usa margem por vaga, reserva das taxas de ida e volta e arredondamento para baixo. A carteira sem vaga pode recusar a oportunidade enquanto a outra aceita.
- A projeção usa preços finais já com spread e slippage. Um fill observado só serve como referência indivisível quando há entrada e saída simples, vínculo único, custos completos, funding comprovadamente zero e preço compatível com o resultado. Não se supõe que o tamanho maior teria liquidez. Parciais, entradas recusadas, funding e marcações que exigem outros dados dependem de evidência de destino. Um spread acima do limite rejeita ambas. Uma recusa por profundidade depende do tamanho e exige mais evidência.
- A fita opcional de destino tem até 16 MiB. O caminho é `.state/strategy-observe/<digest([scope, campaign])>.jsonl`, com `scope` gerado por `live_scope` ou `paper_scope`. O contrato `shadow.destination.v1` é exercitado em `test_digest_bound_execution_tape_and_cost_timing`. Cada linha exige escopo, campanha, hash do recibo, estratégia vencedora, lado, contrato, evidência, conhecimento em UTC ms, preços, taxas em fração, alavancagem, lote, mínimos e quantidade máxima executável. Use `observations` para marcas e liquidações com `at`, `kind`, `mark` e `rate` no funding. A cobertura explicitada em `fundingComplete` só vale até o evento correspondente. Os dados precisam de procedência revisada antes de qualquer uso econômico. O painel não escreve nem importa esses arquivos pela rede.
- O AlgoMaker 0.0.219 disponibiliza portfolio.run, split, montecarlo, estrutura e dimensionar. O RPC de portfólio recebe parâmetros e progresso. Não foi comprovado um adaptador para as sequências de decisão do Syfra, votos P0 na segunda carteira e cobertura de fills por recibo. O cálculo complementar utiliza o contrato de reserva do executor, a seleção original e as estatísticas do Health. Não executa o runner do motor.

A simulação não estima fila, latência alternativa, impacto de ordens, liquidação, transferências de carteira ou variação intrabar sem evidência. O preço e os custos de cada entrada ficam conhecidos no evento de execução. O resultado de posições simultâneas depende da qualidade das marcas. A camada não envia ordens, não altera limites e não permite promover uma política. Uma conclusão econômica requer período prospectivo pré-registrado, fluxos conciliados, parâmetros congelados, cobertura das oportunidades sem fill e avaliação fora da amostra.

### Verificação e reversão

```sh
python3 -B -m unittest execution.tests.test_strategy_health execution.tests.test_observe execution.tests.test_shadow_portfolio execution.tests.test_system_view
npm run typecheck
npm run validate:matrix
```

Confira a idade da conciliação, recibos sem decisão atribuível, lacunas, ausência de veto aplicado e as divergências entre as duas carteiras a cada revisão. Para encerrar a observação isolada, interrompa somente o processo local `execution.observe` dessa sessão. Preserve o SQLite isolado, o histórico e a política nativa. Para voltar ao P0, restaure apenas os arquivos da entrega P1. Não reinicie nem desligue o executor para reverter a visualização. As posições, ordens e proteções continuam sob a gestão original.
