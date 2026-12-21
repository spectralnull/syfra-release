# Strategy Health P1 · operação e reprodução

[Documentação](../README.md#validação) · Validação

## Escopo e referência

O experimento compara o resultado da mesma sequência de oportunidades com a admissão original (A) e com suspensões hipotéticas por saúde (B). O saldo real é uma terceira série, usada para conciliação. O painel em **5:system → Strategy → Health → Shadow Portfolio** mantém o destino da topbar e o layout existente. O período visual das outras métricas não muda o capital inicial das simulações.

A referência é o P0 com persistência por fechamento, protocolo 2 e política Observe de hash `d346648772bb05c65257c0c1001dfd765dc0d84644a4e222b342b857e426b786`. O mínimo e a janela são 30, PF mínimo 1, persistência 2, cadência 600 s, conciliação válida por 90 s, recuperação com 30 fechamentos, 24 h e PF 1. Nenhuma ação financeira é autorizada. Paper Enforce e Live Enforce permanecem desativados. A política não é sobrescrita pelo serviço.

O inventário do AlgoMaker 0.0.219 inclui ferramentas de portfólio, dimensionamento e Monte Carlo. Não foi identificado contrato compatível com o cursor do Monitor, a fita de profundidade por tentativa e os votos P0 independentes em B. O Syfra reaproveita seleção, reserva, arredondamento, leitura dos lotes, cotação, varredura de níveis, carteira e estatística existentes. O serviço não usa RPC do motor.

## Protocolo congelado

* **Historical Replay** começa na assinatura. O arquivo `shadow.destination.v1` continua aceito. A política de execução deve ter sido registrada antes do primeiro sinal e permanecer compatível. Spread pode justificar recusa independente do tamanho. Uma recusa por profundidade sem níveis pode deixar a carteira alternativa indeterminada. Os dois recibos anteriores à coleta permanecem no denominador histórico.
* **Prospective Shadow** começa na primeira fotografia reconciliável com gravador ativo, coleta passiva configurada, fila drenada, Health compatível, capital dedicado conhecido e conta naturalmente zerada. Posições herdadas, ordens em trânsito, divergência de identidade e custos pendentes impedem T0. Os últimos resultados alimentam só o estado estatístico inicial. T0 registra o cursor, versão, política, critérios de saída, universo e as duas parcelas de capital. A identidade inclui caminho do ledger, venue, ambiente, conta, UID pseudonimizado e campanha. Mudanças de limite, alocação ou assinatura separam trechos.
* A unidade de comparação é o recibo da oportunidade. A variante vencedora segue o ranking de `engine.eligible`. Veto não promove a variante seguinte. O contrato atual modela pares lineares Bybit e BingX em USDT, margem por vaga, IOC, FOK ou mercado e saídas temporizadas. Um novo membro exige identidade elegível observada antes da decisão. Fila GTC, bracket, impacto, liquidação e fills parciais hipotéticos ficam fora do modelo. Não há empréstimo de preços Bybit para fills BingX.
* A e B recebem o mesmo livro disponível até a decisão. A prioridade é o livro do executor e depois uma amostra pública contemporânea do mesmo ativo. A quantidade usa `entry_terms`, as taxas e a alavancagem observadas. O preço é o VWAP dos níveis suficientes. O spread já integra esses preços. As saídas usam o primeiro livro observado após o vencimento dentro de 15 s e a alíquota de taker congelada na entrada. A simulação não afirma execução efetiva. Um livro truncado aquém do limite não demonstra recusa para outra quantidade.
* As marcas são amostrais, com intervalo alvo de 30 s e limite de evidência de 90 s. O serviço procura o próximo settlement e consulta o histórico público do intervalo inicial e das liquidações. Sem taxa ou marca de settlement verificável, o trecho dependente é inconclusivo. A carteira B só acumula votos sobre seus próprios encerramentos líquidos. Para horários iguais, lacunas, funding, marcas, saídas, fluxos e entradas têm essa precedência. A ordem de publicação desempata entradas. A visão reconciliada pode receber evidências tardias. Cada leitura preserva a hora em que foi conhecida.
* A hipótese é Δ equity positivo e Δ DD máximo ajustado negativo. A comparação usa a mesma base A/B, custos, mandato e restrições. O resíduo é Δ equity menos perdas evitadas, mais lucros sacrificados, menos contribuição adicional, diferença de tamanho e contribuição em aberto. Não se soma novamente funding ou taxas. PF sem perdas e expectativa sem trades ficam indisponíveis. Não houve busca de parâmetros, teste de benefício ou critério automático de promoção. Acompanhe cobertura, concentração e estabilidade ao longo da campanha antes de qualquer decisão posterior.
* Uma lacuna posterior interrompe a série no último evento válido. Releia o mesmo segmento após recuperar os fatos originais verificáveis. Em perda permanente, registre o motivo e preserve a evidência anterior. Em janela autorizada, com o observador parado e o vínculo conferido, uma execução avulsa de `python3 -B -m execution.observe --runtime "$RUNTIME" --live "$LIVE" --target "$SCOPE" --binding "$BINDING" --passive --new-segment` inicia a espera de outra base comum. Verifique o marcador de segmento antes de retomar. Não concatene os resultados.

## Arquivos, migração e continuidade

A migração é aditiva e local. O checkpoint anterior em `.state/strategy-observe/<binding>.sqlite3` permanece no mesmo caminho. Novas chaves de metadados não retroagem. Os sufixos `.study.sqlite3`, `.market.sqlite3` e `.flows.sqlite3` isolam estudo, mercado e extratos. O esquema `shadow.market.v2` cria fatos ordenados, SHA-256, índices, cursores e registro de arquivos na primeira escrita. O ledger operacional e o outbox usam modo ro, query_only e transação de leitura. Nenhuma migração de conta, autorização ou campanha.

O gravador opcional usa uma fila de 1.024 fatos, lotes de 256 e retenção quente de 90 dias por padrão. Ajustes explícitos em `SYFRA_EVIDENCE_QUEUE`, `SYFRA_EVIDENCE_BATCH` e `SYFRA_EVIDENCE_DAYS` só afetam a captura. O arquivo comprimido é conferido antes da remoção do lote quente. Arquivos frios, checkpoints, estudo e extratos são preservados. Monitore espaço continuamente. Cada oportunidade pode gerar muitas amostras até o timer. A coleta pública faz no máximo uma requisição por ciclo de pelo menos um segundo, com 128 oportunidades simultâneas e prioridade para saídas. Contenção, saturação e ausência de campos podem reduzir cobertura. A interface limita o traçado a 512 eventos e a fiscalização a 100 recibos. Replays longos consultam o histórico do trecho.

Para uma falha SQLite, confira usuário, caminho resolvido, modo dos diretórios e presença e permissões de `-wal` e `-shm`. Uma leitura avulsa pode falhar mesmo com o arquivo principal legível. O serviço tenta novamente BUSY e LOCKED, registra a classe SQLite e reabre uma transação no ciclo seguinte. Nunca use immutable, remova arquivos auxiliares ou altere journal e permissões do ledger ativo. Use backup consistente em cópia descartável. O teste de permissões reproduz uma causa possível. A causa do incidente anterior permanece indeterminada sem seu código de erro.

## Acompanhamento automático

O Monitor Paper e os executores compartilhado e dedicado da Bybit mantêm a política existente. Observe é o padrão em ausência de política assinada. A tabela aditiva `health_forward_base` congela o primeiro saldo elegível por escopo e campanha com o cursor dos sinais. O resultado de lotes fixos usa as propostas contemporâneas sobre execuções vinculadas, resultado líquido, taxas e funding do destino. O capital Live é limitado pelo orçamento, reserva Monitor e recursos livres após a reserva manual. O comparador não redistribui margem, não estima entradas extras e mede drawdown somente nos fechamentos definitivos. A ausência de custo, encerramento, mandato ou identidade deixa a comparação indisponível. A alteração de política ou alocação invalida a base de lotes fixos. O período visual não redefine o início. O replay Paper exclui o estudo prospectivo.

Os workers carregam o observador por conta no início normal. O observador segue o controle geral e respeita vínculos explícitos e bloqueios exclusivos. O heartbeat dedicado da Bybit é independente do compartilhado. O modelo de profundidade preserva a referência e o livro de destino da tentativa, incluindo a tolerância de mercado Bybit. Testnet exige referência separada. Quando falta a marca de liquidação do funding, a taxa isolada não permite reconstruir o custo. A captura pública usa o destino e a referência OMEX é apenas informativa. A conta precisa estar naturalmente plana para o início econômico.

Para voltar à gestão externa dos observadores, use `SYFRA_AUTO_SHADOW=0` na próxima carga autorizada do executor. Essa opção desativa a supervisão automática do serviço de profundidade. As instâncias explicitamente registradas e os checkpoints nativos continuam independentes. Para reverter o código, restaure a revisão anterior de forma coordenada e preserve tabelas, arquivos de campanha, diário, gravações e proteções. O desligamento interrompe a gestão local, e posições e ordens podem permanecer na exchange.

## Implantação separada opcional, sujeita a autorização

As etapas abaixo pertencem à janela operacional. Nenhuma delas integra a validação. O modelo Linux pressupõe a árvore em `%h/Projects/SPECTRALNULL/syfra`, Python do sistema, systemd de usuário e a mesma identidade Unix do operador. Use os caminhos absolutos do runtime do Monitor e do diretório do ledger, o escopo da topbar e o digest de 64 caracteres verificado por `execution.observe.binding`. Não publique o arquivo de registro local.

1. Com o observador de sessão ainda ativo, execute a pré-verificação. Verifique a unidade, o vínculo, o hash da política e o relógio. A continuidade após logout e boot requer serviço habilitado, gerenciador de usuário persistente, volume montado e, nesta configuração, `Linger=yes`. Não habilite linger automaticamente.
2. Preserve os bancos com backup SQLite consistente. Registre cursor, último recibo e início do Observe. Encerre somente o observador de sessão identificado, depois da autorização de passagem. O processo anterior ao P1 pode não usar flock. O instalador procura uma sessão antiga e o novo processo mantém lock exclusivo. Não mate o executor. O comando install registra o vínculo e instala o template. O comando start habilita e inicia exclusivamente a instância selecionada.

```sh
bash execution/systemd/observe.sh preflight "$BINDING" "$RUNTIME" "$LIVE" "$SCOPE"
systemd-analyze --user verify --man=no execution/systemd/syfra-observe@.service
loginctl show-user "$(id -u)" --property=Linger
bash execution/systemd/observe.sh install "$BINDING" "$RUNTIME" "$LIVE" "$SCOPE"
bash execution/systemd/observe.sh start "$BINDING"
bash execution/systemd/observe.sh status "$BINDING"
bash execution/systemd/observe.sh logs "$BINDING"
```

3. Confira o cursor recuperado, atraso, usuário, disco, pausas de energia, painel e escopo. A unidade integra o controle geral existente com confirmação. O painel continua disponível. Interromper ou reiniciar o conjunto interrompe a gestão local enquanto ordens e posições podem continuar abertas na corretora. Vínculo, política ou Factory incompatíveis encerram a observação sem reinício em loop. Após passagem ao nativo, o serviço deixa os checkpoints antigos intactos e continua como coletor de evidências.
4. **Captura do executor em janela distinta.** O processo BingX já em memória não recebe os hooks novos. Revisar o pacote do worker, engine, estratégia Health, adaptador BingX e gravador de evidências. Configurar `SYFRA_EVIDENCE_BINDING` apenas na unidade de execução correspondente. A captura só começa quando esse executor carregar a versão nova. Antes de qualquer recarga autorizada, conferir conta naturalmente plana, ausência de ordens e proteções em trânsito, sincronismo, acesso ao ledger, recuperação e responsáveis disponíveis. Não provocar fechamento. Não alterar o Monitor, a campanha, o capital ou o serviço Bybit por causa desta coleta.
5. Verificar logout e reboot em janela autorizada, incluindo o mesmo cursor, nenhuma duplicação e retomada do heartbeat. Sem esse teste, continuidade real segue pendente.

## Extrato local e evidências

O [coletor automático da BingX](../operacao/system.md#movimentações-de-capital-na-bingx) alimenta o painel da conta. O estudo da campanha mantém a importação de extratos revisados em base separada para preservar a proveniência e evitar duplicação. O conector local `ingest(db,binding,fetch)` recebe páginas apenas de leitura com cursor e cobertura comprovada. O CLI aceita uma lista JSON, com `next` em cada página intermediária. Use um extrato previamente revisado e conciliado. Exemplo sintético de uma página, com a mesma chave substituída nos dois campos.

```json
[{"binding":"DIGEST","records":[{"schema":"shadow.flow.v1","binding":"DIGEST","id":"example-1","source":"statement","kind":"deposit","asset":"USDT","amount":"25","fx":"1","at":2000,"known":2100,"revision":1,"before":"100","after":"125"}],"coverage":{"start":1000,"end":3000,"known":3100,"reconciled":true,"evidence":"reviewed-statement-digest"}}]
```

Use UTC em ms, valor assinado e USDT por unidade em fx. Identidades de origem e transferência são preservadas por hash. Correções incrementam revision e preservam known. Entradas e saídas internas usam transfer-in e transfer-out com o mesmo campo transfer. A conta usa deposit, withdrawal e pernas de transferência. Allocate e release, em minúsculas, afetam somente o mandato A/B. Conversion, fee, rebate, funding e pnl, também em minúsculas, ficam separados. Nenhuma variação inexplicada recebe classificação automática.

A cota inicial vale 1. Imediatamente antes de cada fluxo externo, avalia-se a cota pelo patrimônio anterior dividido pelas cotas em circulação. Emitem-se ou resgatam-se cotas pelo valor do fluxo dividido por essa cota. Retorno é a variação percentual da cota. DD é a queda percentual desde o pico e o máximo é a maior queda observada. Fluxos simultâneos compartilham avaliação anterior e posterior conciliadas. O dia começa às 00h UTC. Denominador inválido, extrato incompleto ou falta de avaliação tornam o ajuste indisponível.

```sh
umask 077
python3 -B -m execution.health_flows --binding "$BINDING" "$STATEMENT"
python3 -B -m execution.health_projection --binding "$BINDING" --at "$UTC_MS" > "$EVIDENCE"
python3 -B -m execution.health_projection --replay "$EVIDENCE"
```

O exportador completo entrega `shadow.replay.v2` quando há base e fita de destino. O JSON do painel é um resumo `health.v1` para a janela Evidências. O hash identifica conteúdo e não autentica a origem externa. Não publique o arquivo completo sem revisão.

## Primeira oportunidade e reversão

- Verifique escopo da topbar, begin do Observe, T0, versão congelada e conciliação recente. Zero sinais significa aguardando.
- Compare sequência, horário, variantes, vencedor e contrato com o recibo. Confira tentativa, livro, origem, spread, limite, quantidade, custos, decisão, razão e veto aplicado igual a zero.
- Confirme que A e B coincidem até o primeiro efeito do Health. Acompanhe marcas, funding, saídas inclusive exclusivas e resíduo. Verifique a conta real e fluxos à parte.
- Investigue alertas, divergência de série, fila e disco em cada checkpoint. Preserve o segmento e bloqueie interpretações econômicas dependentes em caso de lacuna.
- Para recuperar falha transitória, corrija a disponibilidade da cópia ou do armazenamento e use status, logs e start da instância autorizada. Para reverter, use `bash execution/systemd/observe.sh rollback "$BINDING"`. A instância é desabilitada e o registro arquivado. Preserve todos os bancos, gzip e o template compartilhado. A reversão do executor requer outra janela segura para remover a variável e recarregar a versão anterior. Para reverter apenas a visualização, restaure os componentes da interface. Nenhuma etapa exige apagar o histórico ou reenviar ordens.

## Reprodução técnica

```sh
python3 -B -m unittest execution.tests.test_health_study execution.tests.test_observe execution.tests.test_strategy_health execution.tests.test_shadow_portfolio research.tests.test_power
python3 -B -m validation.capture_benchmark
npm run validate -- plan --base HEAD
npm run validate:matrix
```
