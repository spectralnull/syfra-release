# Verificação do Factory, Monitor e Setup

[Documentação](../README.md#validação) · Validação

## Escopo e referência

Comparação local com `ae85dd249e5b44b809add22c67589736f2c3e10d` em 13/12/2026. Foi guardado um build de referência da árvore antes da edição. A árvore já incluía trabalho local na janela Evidências e no registro de validação. Houve edições simultâneas nessas áreas e na lista de distribuição. O plano comum inclui essas diferenças. Os arquivos privados ficam fora do ensaio. A referência visual foi o kit Factory v2. A medição abaixo usa o aplicativo React no gerenciador de janelas do Syfra.

- `normalizeSnapshot` continua aceitando PASS da mesma campanha. Propaga também timeframe, dias OOS e a indicação de PF infinito, quando publicados. O Setup mantém as condições, parâmetros, cobertura BingX e recibos originais. A fonte de estratégias não fornece uma série de PnL por operação.
- O feed local fornece snapshots. A identidade da aprovação é a campanha e o ID completo da estratégia, pois o Factory publica um PASS por variante e não envia um ID separado de evento. A animação exige avanço da contagem de avaliações, data de processamento dentro do intervalo observado e publicação em ordem. O Factory limita `recent` aos 16 resultados mais recentes. Um PASS sem data permanece na lista sem gerar raio. O Replay usa as avaliações publicadas e a sessão atual.
- A troca de conta remonta o workspace. Na reabertura, após falha de leitura ou retorno de aba, o primeiro snapshot local define uma nova referência para os efeitos. Até quatro slots compartilham o relógio da órbita. A chegada só acende a linha. Cancelamentos liberam o efeito sem decidir o resultado.
- Monitor, Setup e Factory compartilham filtro e seleção. O contador da lista do executor, o controle de campanha em Actions, o acesso a Flow e os sinais permanecem independentes dos efeitos. Os módulos visuais novos estão no inventário e na lista explícita de distribuição.

## Reprodução offline

Use Node 22.22.1, npm 9.2.0, TypeScript 5.9.3, Vite 7.3.8, React 18.3.1 e Python 3.14.4. O teste do navegador usa Playwright local e Chrome headless. `PLAYWRIGHT_MODULE` aceita o caminho para o módulo ESM instalado e `CHROME_PATH` o caminho do executável. A página é servida por interceptação, sem abrir servidor de campanha. O teste bloqueia destinos externos e acusa escritas inesperadas na execução e no controle. O gateway da suíte usa portas temporárias de loopback.

```sh
mkdir -p .state/validation
export TMPDIR="$PWD/.state"
out=$(mktemp -d .state/validation/factory.XXXXXXXX)
npm run validate -- plan --base HEAD
npm test
npm run build -- --mode test --outDir "$out/next"
FACTORY_REPORT="$out/after" node tests/factory.browser.mjs "$out/next"
npm run validate:matrix
python3 -B packaging/macos/build_zip.py --output "$out/candidate.zip"
python3 -B -m validation run --base HEAD --archive "$out/candidate.zip" --json > "$out/report.json"
```

O build já executa `npm run typecheck`. Para a referência, gere a mesma saída do build em `$out/base` na revisão anterior e use o script da candidata com `FACTORY_REPORT="$out/before" node tests/factory.browser.mjs "$out/base" --baseline`. Para repetir apenas as interações, acrescente `--quick`. Depois de um commit use a revisão de referência explícita em lugar de HEAD. Guarde os dois `report.json` do Chrome, as capturas e o ID publicado em `.state/validation/v1`.

## Ajuste do repouso azul

O teste rápido (`--quick`) abre uma campanha simulada em pausa nas duas pontas e verifica a ausência do rodapé em repouso e na mineração. A qualidade é sempre automática. O teste simula desenhos lentos para acionar a redução de custo e usa a preferência do sistema para verificar o movimento reduzido. Com a mesma campanha e a mesma orientação, a área de desenho em foco passou de 1036 × 546 para 1036 × 577. A referência imediata inclui a primeira revisão local do Factory, anterior à remoção dos controles.

Em `orbitModel.test.ts`, confira 1.826 partículas no azul contra 2.435 na mineração em qualidade plena, com a mesma quantidade de vértices dos filamentos. As luzes das estratégias do Monitor continuam independentes dessa redução. A tabela a seguir registra a primeira revisão, ainda com o seletor de qualidade.

## Continuidade do desenho em repouso

Referência de 17/12/2026 em `69e45454f043`. Use a suíte acima com dados simulados. O teste de geometria também integra a verificação `render` da validação comum.

- Alterne entre Monitor ativo e ambas as pontas em pausa. Antes, a remoção do rodapé apagava o toroide por um quadro. O teste do Chrome lê uma faixa central do bitmap a cada mudança de tamanho, inclusive antes do próximo quadro. Ao arrastar o canto da janela flutuante, confira que o toroide continua visível.
- Em repouso, incline até o limite com sete toques em ↑ e restaure com Home. A campanha sintética `sample-0` em 775 × 407 px antes perdia até 30 px de filamentos. Agora o enquadramento considera uma volta inteira e a deformação dos filamentos. Confira as bordas e a escala constante, inclusive em janela estreita. O zoom de inspeção e a poeira decorativa ficam fora desse limite.
- A volta azul mantém 80 s. Em tela de 60 Hz, espere cerca de 20 desenhos/s em condições normais e 12/s em economia. O teste simula seis desenhos caros, confere a simplificação das descargas e exige retorno automático após 30 desenhos seguidos abaixo de 4 ms. Com movimento reduzido a órbita só redesenha sob demanda.

Após integrar, repita o ensaio após alterações no rodapé, na projeção, na resolução ou no relógio compartilhado. Verifique a origem da descarga no filamento e o mesmo ID no Monitor e no Setup. A reversão desta correção abrange `StrategyDesk.tsx`, `StrategyOrb.tsx`, `orbitPaint.ts`, `orbitModel.ts` e os testes correspondentes. Preserve as demais mudanças e o estado da execução.

## Cenários e medições da primeira revisão

Com SOLUSDT no filtro, a versão anterior inseria uma linha temporária para um contrato fora do filtro. A candidata registrou a aprovação e manteve zero linhas extras. O ensaio também cobre arraste, clique em pontos sobrepostos, dez variantes de SOL, paginação pelo teclado, foco bidirecional, busca vazia, amostra curta, painel estreito, alternância de contas fictícias, replay de demonstração na versão original e [replay de campanha na versão atual](actions-validacao.md#mesas-vazias-e-replay-de-campanha), reconexão, linha reciclada, oclusão, janela flutuante, foco exclusivo, Eco, Off e movimento reduzido. Seis confirmações em lote entram no registro com no máximo quatro descargas.

Chrome 159.0.8154.58, janela de 1440 × 810 e DPR 1. Com o rodapé de controles, o Canvas passou de 775 × 407 a 775 × 376. As variantes usam 51 contratos sintéticos, dados determinísticos e relógio simulado a partir de 24/05/2025 às 12h UTC. O navegador usa o relógio monotônico real para animação. Por cenário, 12 desenhos de aquecimento, 90 amostras de desenho e 20 cliques alternados nas duas primeiras linhas. Cada célula mostra referência → candidata.

| Estratégias | Desenho p50/p95 (ms) | Intervalo p50/p95 (ms) | Clique p50/p95 (ms) | Heap JS (MiB) |
| --- | --- | --- | --- | --- |
| 33 | 0,6 / 0,9 → 0,8 / 1 | 33,3 / 33,4 → 33,3 / 33,4 | 17,3 / 17,6 → 16,7 / 17,4 | 4,26 → 4,28 |
| 128 | 0,6 / 0,9 → 0,6 / 0,9 | 33,3 / 33,4 → 33,3 / 33,4 | 17,2 / 17,4 → 16,7 / 16,8 | 4,46 → 4,46 |
| 510 | 0,6 / 0,9 → 1,3 / 1,7 | 33,3 / 33,4 → 33,3 / 33,4 | 17,2 / 17,5 → 16,6 / 17,4 | 4,55 → 4,7 |

O custo inclui o callback de desenho em JavaScript. O intervalo é entre quadros que desenharam a órbita. O clique mede do disparo sintético ao próximo callback de animação. O heap é de toda a página, medido após coleta forçada antes do aquecimento. A comparação cobre a experiência de cada versão com as mesmas entradas. Ela não isola o custo da GPU, a composição final da tela ou a latência de rede. É uma rodada local, sem garantia de desempenho em outro equipamento.

## Retorno de Flow para Research

Em 17/12/2026 (America/Sao_Paulo), o build de referência de `cfbd32fd8308e1de37edc1e257c8d1bce7617881` reproduziu o piscar. A saída de Research limpava a leitura de controle e preservava os resultados. Durante o retorno, um único canvas entrava em Monitor, mostrava cinco aprovações e o Setup antigo e voltava a Repouso assim que chegava a confirmação de encerramento.

O estado de apresentação em `useWorkerControl` acompanha a mesma conta que mantém o feed. A revisão usada para emitir comandos continua sendo descartada ao sair. Em `StrategyDesk`, Factory, Monitor, Setup e o seletor de replay local respeitam a mesma visibilidade. A primeira consulta aguarda o controlador. Uma falha posterior preserva o último encerramento conhecido. A troca de conta remonta a mesa e o replay usa a própria gravação.

### Reprodução local

Use o ambiente Linux e as dependências locais acima, com Node 22.22.1, Python 3.14.4, Playwright 1.65.1 e Chrome 159.0.8154.107. O navegador intercepta as requisições e usa um perfil descartável. O teste simula uma campanha concluída com cinco estratégias, Monitor em `waiting_approval`, relógio iniciado em 24/05/2025 às 12h UTC e encerramento na revisão 83. A resposta de controle é retida até a chegada dos resultados e pelo menos dois quadros. O observador registra cada mudança de estado da órbita, número de linhas, detalhes, rodapé e quantidade de canvases.

```sh
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
mkdir -p .state/validation
export TMPDIR="$PWD/.state"
out=$(mktemp -d .state/validation/research-flash.XXXXXXXX)
npm run validate -- plan --base HEAD
npm run typecheck
node_modules/.bin/vitest run --pool=threads --maxWorkers=3 --dir src
node_modules/.bin/vite build --mode test --outDir "$out/bundle"
FACTORY_REPORT="$out/factory" node tests/factory.browser.mjs "$out/bundle"
FACTORY_REPORT="$out/actions" node tests/actions.browser.mjs "$out/bundle"
printf '%s\n' '{"schema":1,"kind":"development","base":{},"candidate":{},"declared":{"console":["visual"],"trading-ui":["visual"],"orbit":["visual"]}}' > "$out/scope.json"
python3 -B -m validation run --change "$out/scope.json" --fresh --json > "$out/report.json"
```

Compare `return-pending.png`, `return-confirmed.png` e `report.json` na saída do Factory. Para reproduzir a falha, rode o teste atual apontando para o build anterior e usando `--quick`. A opção `--baseline` é reservada ao ensaio histórico de animações.

- A abertura inicial, a volta após encerramento, o erro HTTP 503 depois do encerramento e a espera pelos dados da campanha seguinte conservaram Repouso, zero linhas e nenhum detalhe de estratégia. A campanha ativa voltou a Monitor com cinco linhas. O Monitor pausado preservou a lista em Repouso. Todos os cenários mantiveram um único canvas e nenhuma aprovação retroativa.
- A comparação adicional em 1920 × 960 com seleção BingX simulada confirmou a mesma correção. Tipos, build, 485 testes em 65 arquivos e os ensaios de navegador de Factory e Actions passaram.
- O relatório local `.state/validation/v1/48b7d9f8206479f9244f186f59eb33c32da7cb2b53f7fcb0889a18e4fa8e3ac4.json` registra dez verificações técnicas aprovadas. A preservação operacional aguarda observações. O plano global ainda aponta comparações pareadas pendentes de outras alterações em pesquisa, campanha e execução. Efeito econômico e resultado quantitativo não se aplicam à apresentação. Nenhuma ação financeira foi autorizada ou enviada.
- Após integrar, confira as transições com leituras de controle lentas e a ausência de comandos de campanha até a nova leitura. Para recuar, reverta apenas as alterações desta correção em `StrategyDesk.tsx` e `useWorkerControl.ts`. Preserve os testes como evidência, as revisões do controlador, os históricos, os serviços e as proteções das posições.

## Cobertura no Monitor

Em 18/12/2026, a comparação com `a99c4005ed5597b8e73ee5e0ea883cd13e874b84` usou o build local anterior e o atualizado, ambos com a ausência preexistente de `public/syfra.svg`. O cenário simula 508 contratos cripto e 254 de ações em Bybit → Paper Bybit. O relógio parte de 24/05/2025 às 12h UTC. A referência exibia dois acessos e o do Factory desmontava o canvas. A versão atual mantém a cobertura no alto do Monitor, com a mesma origem, destino e contagem do snapshot.

Com o ambiente de [validação local](validacao-continua.md#confirmar-a-origem-do-quantinsight-lite) e o navegador da seção de reprodução, execute na raiz do Syfra.

```sh
out=$(mktemp -d .state/validation/coverage.XXXXXXXX)
npm run validate -- plan --base HEAD
npm run typecheck
node_modules/.bin/vitest run --pool=threads --maxWorkers=3 --dir src
node_modules/.bin/vite build --mode test --outDir "$out/bundle"
FACTORY_REPORT="$out/after" node tests/factory.browser.mjs "$out/bundle" --quick
python3 -B -m unittest validation.tests.test_documentation
python3 -B -m validation run --base HEAD --json > "$out/report.json"
```

Para repetir só este caso, substitua `--quick` por `--coverage`. Para o build anterior, use o teste atualizado com `--coverage --baseline` e outra pasta de saída. Compare `coverage.png` e os campos `coverage.onFactory` e `coverage.onMonitor` de `report.json`. O Chrome 159 registrou 1 e 1 antes, 0 e 1 depois. O roteiro verifica a busca independente, Enter e Espaço, largura de 330 px, zero e ausência de contagem e a tabela de resultados por contrato. Tipos, build e 506 testes passaram.

Após integrar, confira se o total acompanha a campanha e se o desenho permanece ativo durante a consulta. Para recuar, restaure apenas este ajuste em `StrategyDesk.tsx` e `strategies.css`. Preserve os relatórios, as campanhas, o histórico, as posições, as ordens e as proteções. O ensaio visual offline não mede desempenho econômico, prontidão operacional nem autoriza execução.

## Integração e reversão

Em cada revisão, repetir o ensaio e conferir os três tamanhos, o total do registro após rajadas, a correspondência de ID nos três painéis e a ausência de raios atrasados ao retomar a mesa. Investigar aumentos persistentes de custo, trocas de seleção e efeitos sem PASS antes de promover uma versão. Para reverter, restaurar apenas as mudanças desta interface, projeção do feed, testes e respectivas entradas do registro e do pacote, preservando as demais alterações da árvore. Recompilar o cliente sem mudar o estado do worker. Manter históricos, ordens, posições, proteções e relatórios.

A validação é técnica. Benefício econômico não se aplica à mudança de apresentação. Observação operacional e teste de instalação em macOS seguem fora do ensaio. Nenhuma campanha foi iniciada ou ordem enviada. O resultado não autoriza operação.
