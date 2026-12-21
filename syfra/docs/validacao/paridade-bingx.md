# Distância de ROI e validação da carteira BingX

[Documentação](../README.md#validação) · Validação

[Reprodução](#escopo-e-reprodução) · [Dados do replay](#histórico-de-execução-para-o-replay-da-carteira) · [Mineração com replay pendente](#mineração-com-replay-pendente) · [Alavancagem](#alavancagem-no-backtest-individual)

## Escopo e reprodução

Referência local de 17/12/2026, Syfra `69e45454`, worker `325b7686`, QuantInsight Lite `8495c31d` e AlgoMaker `0.0.219`, com alterações locais. O pedido em `research/tests/paridade_bingx.txt` reproduz o texto de aceite. Os testes usam diretórios temporários, catálogos, livros, identidades e relógios simulados. Nenhum endpoint real é necessário.

Antes, o texto sem `exitReferences` falhava ao interpretar a distância, e o valor por posição mais a divisão igual produziam uma pergunta. Incluir o mapa inteiro no texto ultrapassava o limite de 12.000 bytes. A prévia e a retomada podiam ordenar as modalidades de maneira diferente. Agora a captura é local, separada do prompt. O comando interno de pesquisa usa ID e SHA-256 dentro do limite de 8 KiB. O controlador recompõe as referências antes de validar o perfil e vinculá-lo à campanha. A declaração manual de referências continua disponível para estudos. Não habilita a validação de carteira por si só.

No ambiente de testes do motor, com o checkout do worker e QuantInsight no caminho de importação, executar na raiz do Syfra.

```bash
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
worker=$(realpath ../zustmme)
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src:$PWD:$worker:$worker/factory:$worker/monitor"
export PYTHONPATH="$PYTHONPATH:${QI_EXTRA_PACKAGES:-$HOME/Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages}"
motor=${ALGOMAKER_PYTHON:-$HOME/.local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python}
"$motor" -B -m unittest research.tests.test_destination research.tests.test_roi_policy execution.tests.test_roi_protection
"$motor" -B -m unittest validation.tests.quantinsight_runtime research.tests.test_account_runtime.ScopedServiceArguments execution.tests.test_venues
npm run validate -- plan --base HEAD
npm run typecheck
node node_modules/vitest/vitest.mjs run --pool=threads --dir src src/research/session.test.ts src/research/MiningReport.test.tsx
```

O registro comum inclui esses cenários no contrato `margin-roi`. Conferir também `src/research/MiningReport.test.tsx`. O inventário local do AlgoMaker 0.0.219 informa o backtest e WhatIf por ID de estratégia com remoção percentual. Esses contratos não especificam reprodução de livros externos com margem compartilhada, preenchimentos e dois lados da conta. Mantêm-se o avaliador nativo, o ledger do Factory, `exit_policy.historical` e `Factory.closed_net`. O adaptador adicional consome os sinais da evidência publicada. A licença operacional e a instalação no destino exigem conferência separada.

## Critérios e fluxo

- O pedido de aceite solicita Bybit Linear LAST 15m, V6-A, veto direcional original, 180 dias UTC completos, quatro dias de aquecimento planejado e quatro núcleos. Cada teste começa com 200 USDT e reinveste o patrimônio disponível a 1×. O livro considera taxas, slippage e funding. O PF líquido deve superar 1,20 e o drawdown ficar abaixo de 10%, com pelo menos 20 fechamentos. A remoção de uma operação exige PF acima de 1,15. Remover duas e três é informativo. As três provas partem do livro original.
- O backend confere o destino capturado na topbar, identidade, ambiente, margem dedicada, One-way e catálogo de pares elegíveis. Lê somente as configurações vigentes de compra e venda, sequencialmente, com intervalo de 250 ms entre contratos. Para em erro de transporte. O adaptador continua sem permissão de escrita. A captura percorre o catálogo em instantes distintos. Reconfirma identidade e geração do catálogo ao terminar. Alteração de geração, resposta inválida ou lado ausente impede a confirmação.
- O arquivo `research/distance/<sha256>.json` fica sob a raiz de estado da conta. Contém vínculo opaco, horário Unix em ms por par, versão da listagem, configuração por lado, cobertura, exclusões e erros sanitizados. O hash cobre também a versão da lógica de replay e a revisão do manifesto ou, se o replay não for possível, o motivo da pendência. O recibo público inclui ID, digest e cobertura. Não levar o arquivo de estado para o prompt ou pacote.
- Para T8 o primeiro evento entre TP de ROI bruto de 15% pelo LAST e prazo de oito barras encerra a posição. A 5×, 10× e 20× a distância teórica é 3%, 1,5% e 0,75%, respectivamente. Arredondamento para cima na compra, para baixo na venda. T16 tem somente prazo. O alvo parte do preço executado em cada ambiente. O executor continua usando a margem inicial efetiva e a proteção nativa. Diferenças de preço médio, tick, parcial, taxas, funding e margem efetiva podem mudar o preço e o resultado. O teste de 20× verifica a matemática. O teto publicado no perfil de aceite é de 10× e continua valendo.
- A carteira usa até dez posições, com reserva de até 20 USDT por posição, incluindo custos. O replay consome uma decisão por fechamento e contrato, com as variantes em ordem de PF líquido exato e ID. Executa saídas antes de distribuir vagas. O limite de spread é inclusivo em 15 bps. A janela de 120 s respeita também a validade do sinal. Uma divergência na alavancagem efetiva durante admissão bloqueia a entrada afetada. Uma confirmação posterior exige nova leitura. A gestão de posições já abertas segue a política que as originou.
- A prévia informa as lacunas e o estado do replay. O resultado numérico depende da seleção e aparece somente depois do teste individual. Quando há replay de carteira vinculado, o Factory mantém as aprovações individuais separadas e a lista do Monitor vazia durante a validação. O arquivo `campaigns/<campanha>/execution-replay.json.gz` guarda decisões, recusas, diferenças na contagem de operações, parciais, custos, PF, drawdown e WhatIf por membro. O DD do membro usa as operações dele sobre a base inicial, sem atribuir o saldo dos outros membros. A carteira usa a curva consolidada marcada. O painel WhatIf separa as duas leituras. Sem perdas o PF fica indisponível. Os critérios eliminatórios incidem no estudo individual. Não se acrescenta um limiar de rentabilidade da carteira.
- A execução Live dessa carteira depende da cobertura e da verificação. O Monitor pode acompanhar sinais de referência durante a pesquisa. O executor confere a conta, o recibo, a integridade do replay e a política, inclusive na retomada. A revisão de execução precisa ser compatível. Não há ativação automática nem autorização financeira pelo replay.

## Histórico de execução para o replay da carteira

A leitura autenticada obtém a alavancagem vigente. Ela não reconstrói o livro histórico. O adaptador consome um arquivo de mercado confiável previamente preparado sob a raiz de estado da conta. Não foi fornecido um histórico operacional BingX de 180 dias para esta entrega. Sem manifesto compatível, a mineração na Bybit pode seguir com a captura de alavancagem. Quando a prévia já vinculou o manifesto, a confirmação e o Factory conferem os hashes. Lacunas detectadas durante o processamento invalidam o encaminhamento.

O diretório é `research/bingx-replay/<ambiente>/<fim-UTC-AAAA-MM-DD>/`. Os limites do estudo são inclusivo no início e exclusivo no fim. Para reproduzir o contrato em miniatura, consultar `Portfolio.test_replay_gate_end_to_end` e `tick` em `research/tests/test_destination.py`. O teste de 510 contratos valida o protocolo de captura e prévia com arquivos sintéticos mínimos. Não representa 510 livros históricos completos.

| Arquivo | Campos e unidades |
|---|---|
| `manifest.json` | `version=bingx-execution@1`, `venue=bingx`, `environment`, `binding` da conta, `source`, `marginMode=isolated`, `startMs`, `endMs`, `complete=true`, `symbols` por símbolo Bybit |
| Cada item de `symbols` | Símbolo nativo em `symbol`, `version` do par, `sha256` do arquivo comprimido, `bookComplete`, `markComplete`, `lastComplete`, `fundingComplete`, `fundingTimes` em ms e `maxGapMs` positivo até 60.000 |
| `<símbolo-Bybit>.jsonl.gz` | Um objeto por instante crescente, com `ms`, `bookMs`, `last`, `mark`, `bid`, `ask`, `bidQty`, `askQty`, `tick`, `step`, `minQty`, `maxQty`, `minNotional`, `fee`, `maintenance`, `liquidationFee`, `slippageBps`. Preços e nominal em USDT, quantidades na unidade linear, taxas em fração, idade do livro até 1.000 ms |
| Eventos | `funding` em fração em cada liquidação de funding, inclusive taxa zero. `filledQty` opcional para parcial de entrada. Se houver `leverage` histórica por lado, incluir `leverageMs` conhecido até o evento. Uma divergência fica registrada e invalida o replay |

A série precisa incluir cada mudança relevante para o gatilho, preços e condições efetivas do contrato no instante. A cobertura declarada é responsabilidade do produtor da fita. O replay modela o melhor nível, capacidade observada, slippage, lote, limites e margem isolada linear com taxa de manutenção informada. Não valida margem cruzada, fila de ordens, liquidação com múltiplos escalões não registrados nem latência real da corretora. Saída sem capacidade suficiente, observação inválida, divergência histórica, posição pendente no fim ou ausência de fechamentos deixam o resultado inconclusivo. Congelar a referência atual é um cenário retrospectivo. Sem histórico de alavancagem não há evidência de que a conta tivesse a mesma configuração na época.

## Mineração com replay pendente

Antes da correção de 17/12/2026, `Acceptance.test_missing_book` reproduzia a recusa da mineração por ausência de `manifest.json`. O mesmo pedido com 510 contratos simulados agora deve mostrar a prévia, a cobertura LONG e SHORT e a pendência de replay. Com um arquivo ausente, confira se o aviso indica 509/510 arquivos e preserva 510/510 pares de alavancagem por lado. O agente recebe apenas uma referência opaca à captura.

Use **Retomar pedido** ou **Reavaliar pedido** no recibo antigo. Confira a conta, o fim exclusivo do período e a prévia antes de confirmar. A distância do alvo exige a leitura autenticada da alavancagem por lado e uma nova verificação na confirmação. A captura sem replay usa a origem `syfra-distance-v1/` e o comando compacto `distanceReference`. O controlador valida a captura e recompõe os parâmetros nativos de ROI. O Factory mantém o cálculo e a seleção individuais na Bybit. O recibo informa `destinationReplayGap`. A confirmação não agenda o executor Live.

Para validar a carteira depois, disponibilize os dados e faça uma nova prévia. A chegada posterior de arquivos não altera a campanha já confirmada. A origem `bingx-read-v1/` permanece vinculada ao manifesto original. Mudanças nessa evidência entre prévia e confirmação exigem uma nova prévia. Uma conta divergente ou mudança das alavancagens congeladas impede o uso daquela captura em qualquer modalidade.

### Retomada após atualização do motor de replay

Na referência Syfra `595852a`, mudar apenas o código do replay entre prévia e despacho impedia recompor as referências do Factory. Para reproduzir, execute `research.tests.test_destination` conforme os comandos acima. O caso `test_replay_source_change_preserves_distance_retry` troca a revisão do replay após a prévia e exige um único aceite, os mesmos bytes da captura e nenhuma inicialização Live. O teste de integração também troca a revisão entre a compactação do comando e a leitura pelo controlador.

Em `syfra-distance-v1/`, o SHA-256 da captura continua cobrindo a revisão registrada. A leitura usa o contrato de dados dessa captura e preserva todas as observações por lado. A revisão do simulador de carteira instalado pode mudar. Em `bingx-read-v1/`, o motor continua exigindo a mesma revisão para reproduzir a carteira. Os testes recusam captura adulterada, troca de contrato de dados, mudança de parâmetros e conversão de uma captura com manifesto em referência simples.

Na retomada, confira o mesmo pedido, período e distância, a ausência de ordens e a indicação de replay pendente. Se houver regressão, preserve os arquivos e os recibos e reverta apenas a leitura das referências e seus testes. Uma versão anterior pode voltar a recusar essas retomadas. Não regrave a captura para igualar versões.

Para uma captura já existente, informe o caminho local de `research/distance/<sha256>.json` na variável de shell `captura`. Use o Python do motor e o checkout do worker descritos acima. Execute a segunda linha apenas para ler as séries completas. Ela pode demorar e fica fora do caminho de sinais.

```bash
"$motor" -B -m research.replay_history "$captura"
"$motor" -B -m research.replay_history "$captura" --scan
```

O código 2 indica uma pendência. O código 0 comprova os controles locais executados. A leitura completa reutiliza `stream` e `market` para conferir a sequência, os limites de lacuna, o livro, os valores e os eventos de funding declarados. O teste de um dia passa com 1.440 observações sintéticas. Um arquivo com hash correto contendo apenas um objeto vazio falha na leitura completa. A ferramenta não baixa séries, não cria manifestos, não reconstitui ofertas a partir de candles e não certifica a origem dos dados. A cobertura real e a equivalência da carteira continuam dependendo do produtor e do replay. Para fim exclusivo em 17/12/2026, a janela de 180 dias começa em 20/06/2026 e inclui 16/12/2026 por inteiro.

Em cada integração, confira a contagem de contratos, a distinção entre o resultado individual e o replay, o período e a retomada. O teste de integração usa o controlador nativo com serviços simulados, catálogo fictício e agendador substituído. Ele verifica que o perfil chega ao Factory e que as duas rotas de autorização recusam uma validação pendente. O teste não mede o resultado econômico de uma campanha real.

## Integração e reversão

Antes da primeira mineração, comparar o hash e a cobertura da captura, modo, conta, vagas, prazo, versão da listagem e as duas variantes. Durante a campanha, acompanhar em cada ciclo falhas da API, recusas por lado e consistência da evidência. Em cada atualização conferir reprocessamento, tempo de captura, custo do replay e reconciliação. Os testes demonstram comportamento técnico em simulação. Benefício econômico, desempenho em carga histórica completa e prontidão nativa permanecem em aberto.

Para recuar, preservar o journal, as capturas, os relatórios e todos os bancos de ordens e proteções. Manter a gestão das posições na versão que as reconhece. Com autorização operacional, suspender somente novas admissões, conciliar e restaurar o conjunto de código compatível com os recibos originais. Não converter uma campanha `destination_distance` em `simulated_margin` nem remover a proteção por causa de uma divergência.

## Alavancagem no backtest individual

O perfil `backtest-leverage@1` é opcional. Sem instrução de alavancagem histórica, o recibo indica 1× para o Factory. Os limites do Monitor e a alavancagem da carteira Paper continuam separados. Na retomada, campanhas Paper com resultados anteriores à separação mantêm o cálculo original. O arquivo `backtest-default.json` registra o fator nas novas campanhas Paper que usam nominal ou margem por vaga e têm um múltiplo próprio na carteira.

Somente se quiser usar a captura BingX também no backtest, peça explicitamente a alteração no texto da pesquisa.

```text
Use 200 USDT por backtest independente com backtestSizing=available_equity.
Use backtestLeverage=venue_snapshot no Factory.
Aplique a alavancagem congelada da conta BingX selecionada por contrato e lado.
Para T8 use a mesma captura no cálculo do ROI da margem inicial.
```

O Factory usa **1× por padrão**. O [modelo de 200 USDT](../exemplos/pesquisa-sweep-v6a-200-usdt-1x.md) pede `backtestLeverage=unleveraged` para usar também a simulação de liquidação do AlgoMaker a 1×. Para simular outro múltiplo, solicite explicitamente `fixed_leverage` com `multiplier`. O modo `simulated_margin` calcula o TP sobre a margem da simulação. A escolha separada de `destination_distance` usa a referência do destino para a distância do TP e, sozinha, mantém o nominal histórico original.

A política exige patrimônio disponível, entrada e redução a mercado e saídas por tempo ou ROI. O provedor da captura é o adaptador de leitura da BingX. Ele confere conta, ambiente, orçamento e divisão em vagas antes de congelar as referências. A combinação não altera nenhuma alavancagem na conta. Os modos por pavio, ordens em repouso e reversão usam livros próprios e não aceitam esta revisão. O Monitor mantém o modelo de sinais, o limite autorizado e a divisão de margem próprios.

### Cálculo e limites

- O AlgoMaker 0.0.219 avalia os sinais da estratégia original. Um único `RunCfgV2.max_leverage` e uma única porcentagem por execução não expressam alavancagens diferentes por lado com lotes da Bybit. O adaptador executa a parte nativa de cada posição isolada com a margem efetivamente alocada, teto L e `fixed_pct = 100 × L`. Verifica quantidade, início, direção e alavancagem do motor. As linhas auxiliares só enquadram o evento de entrada e o fim da janela. O encerramento sintético do motor não entra no livro.
- O limite nominal antes do arredondamento é `saldo × L / (1 + taxa × L)`. O lote é arredondado para baixo após o preço com slippage e tick. A margem inicial é `nominal / L`. Taxas, slippage e funding são contabilizados uma vez no livro comum. Cada nova entrada parte do saldo após os resultados anteriores. O funding afeta o saldo da simulação e não recalibra a barreira intraposição do motor isolado.
- O LAST da Bybit alimenta a liquidação nativa. O fechamento por tempo ocorre na abertura prevista. Para TP e liquidação intrabar sem ordem observada, a simulação prefere liquidação e registra ambiguidade. A equity usa MARK nos fechamentos de 15m. PF, drawdown, piso de operações e WhatIf usam o resultado recalculado. A remoção de operações do WhatIf preserva os demais fills originais.
- A captura atual aplicada retrospectivamente é um cenário. O livro individual não reproduz a carteira compartilhada, as faixas de manutenção, o preço de liquidação nem a profundidade da BingX. O replay de execução segue independente. Falta de referência não vira 1×. A prévia conserva a identidade da captura, inclusive quando o histórico de execução não existe.

### Verificação offline e reversão

Com QuantInsight Lite em `QUANTINSIGHT_ROOT` e seu `src` primeiro em `PYTHONPATH`, execute `npm run validate -- plan --base HEAD` e `npm run validate:matrix`. O conjunto `margin-roi` usa o Python do motor e contas simuladas. Confira os testes em `research/tests/test_backtest_leverage.py` e `test_leveraged_request_frozen_both_sides_and_timer` em `research/tests/test_destination.py`. A referência de desenvolvimento é `595852a`. Os cenários sintéticos validam a contabilidade e os contratos. Não fornecem evidência econômica.

Antes de confirmar uma pesquisa, confira o modo, a cobertura por lado e a revisão no recibo. Na primeira execução confira os multiplicadores e o total de liquidações nas estratégias, as quantidades no livro de evidência e os motivos de indisponibilidade. O controlador e o Monitor devem publicar a mesma revisão. A validação não reinicia serviços. Para recuar, mantenha os processos responsáveis pelas posições e o código da revisão necessária para retomada, preserve o diário e as capturas e omita o campo nas novas pesquisas. Nunca edite os recibos anteriores.
