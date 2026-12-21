# Validação do Flow · Positions e Wallet

[Documentação](../README.md#validação) · Validação

## Seleção, revisão de fechamento e pintura automática · 17 de dezembro de 2026

Referência local em `69e45454f043ee9e49995f4acc322ebf42f9f836`, com as mudanças de trabalho já presentes, inclusive a remoção do link de portfólio em FlowWindows. O ensaio comparou as vistas de Positions e Wallet com as mesmas entradas fictícias. O gesto continua usando a identidade, quantidade, referência e revisão capturadas por NetClose. O desenho usa a leitura atual do mesmo lote. Nenhum teste consulta corretoras.

| Ensaio | Antes | Resultado a preservar |
|---|---|---|
| Revisão em 360 × 780, 390 × 844 e 768 × 900 | Cancelar recebia foco fora da área visível | Exibir ambiente, aviso, contrato e os dois botões dentro dos limites do painel e da mesa |
| Mudança de +0,81 para −1,12 USDT no arraste | Núcleo verde com o ganho anterior | Vermelho, −28,0% de ROI e −1,12 USDT com margem de 4 USDT |
| PnL de ±0,00001 USDT | A legenda exibia zero com sinal | Preservar magnitude e sinal no arraste e no ROI |
| Retorno de CLOSED ou filtro sem resultado | Enter levava um lote sem destaque ao NET | O primeiro Enter seleciona o lote e mantém o gesto inativo |
| Paginar 16 lotes após rolar tabela e detalhe | Nome e linha selecionada ficavam fora de vista | Revelar ambos ao paginar e ao voltar do Field |
| Cobrir o centro do NET e redimensionar | O sinal antigo persistia e a imagem sumia | Manter o quadro estático atualizado sem aceitar o centro coberto como alvo |
| Field com múltiplas fileiras | Ligações cruzavam as letras | Reservar as áreas dos rótulos ao pintar as curvas e identificar a seleção no rodapé |
| Fechar o último lote após desligar a animação | Perda do acesso ao seletor | Movimento automático sem seletor e respeito à preferência de acessibilidade |
| Sobrecarga transitória em DPR 2 | Resolução da Wallet ficava reduzida | Após seis pinturas lentas, reduzir a carga e restaurar a qualidade após dois segundos de custo baixo |

### Repetir no Linux

Foram usados Node 22.22.1, Python 3.14.4, Vite 7.3.8, Vitest 4.1.12, Playwright 1.65.1 e Chrome headless 159.0.8154.107. Os dados do navegador vêm de rotas locais interceptadas em `tests/flow.browser.mjs`. O relógio do saldo avança com os eventos simulados. A apresentação usa o relógio do navegador e o fuso America/Sao_Paulo. Use o ambiente local de desenvolvimento e ajuste o caminho do Playwright se necessário.

```sh
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
export PLAYWRIGHT_MODULE="$PWD/../path-of-algo/node_modules/playwright/index.mjs"
export CHROME_PATH=/usr/bin/google-chrome
mkdir -p .state/validation
work=$(mktemp -d .state/validation/flow-check.XXXXXXXX)
npm run validate -- plan --base HEAD
npm run typecheck
node_modules/.bin/vitest run --pool=threads --maxWorkers=3 --dir src src/flow/ src/execution/FlowPanel.test.tsx src/shell/PortfolioSummary.test.tsx src/workspace/model.test.ts
node_modules/.bin/vite build --mode test --outDir "$work/bundle"
FLOW_REPORT="$work/suite" node tests/flow.browser.mjs "$work/bundle"
FLOW_REPORT="$work/gravity" node tests/flow.browser.mjs "$work/bundle" --gravity
printf '%s\n' '{"schema":1,"kind":"development","base":{},"candidate":{},"declared":{"trading-ui":["visual"]}}' > "$work/scope.json"
python3 -B -m validation run --change "$work/scope.json" --fresh --json > "$work/validated.json"
```

Passaram os 170 testes do recorte, as duas suítes de navegador e as oito verificações técnicas do escopo declarado. A validação local tem ID `1af78b29003aca79234ba480724aa4a79fa7a3a2af9ff2f7a310098e8889f014`. As medições de pixels em janelas sobrepostas e sob carga simulada complementam a suíte. O plano geral inclui alterações independentes e lacunas de comparação. A preservação operacional continua sem observações. Efeito econômico não se aplica e a validação não autoriza operações.

Após integrar, observar a escolha do lote em Details, a identificação da conta antes de confirmar, a cor durante mudanças de sinal e a retomada de qualidade ao cessar a carga. Para reverter, retirar em conjunto as mudanças de apresentação em Positions, Wallet e no contrato visual de NetClose. Preservar os dados, o executor, as ordens e as proteções.

## Field sem barra de controles · 14 de dezembro de 2026

Na referência `c08a15bbb8879d87f6ba859a8d9ae72c913f3e6f`, o campo tinha uma segunda barra com controles de vista, movimento e ROI. Com cinco posições simuladas no Chrome 159.0.8154.58 a 1440 × 720 e DPR 1, a área de desenho passou de 870 × 155 para 870 × 185 pixels CSS. O topo do Canvas subiu 30 px, sem deslocar o resumo. Quando a carteira está vazia, o Canvas ocupa toda a área abaixo de Field/Details. O aviso de sincronização da conta permanece disponível.

Para reproduzir, use o ambiente da seção de reprodução com a referência acima no lugar da revisão antiga. Compile as duas versões de Flow em modo `test` e compare `field` nos relatórios de navegador. A versão de referência pode ser executada com `--baseline`. A candidata usa o teste completo. Execute também `npm run typecheck`, `node_modules/.bin/vitest run --pool=threads --dir src` e o plano e a execução de `validation` com `--base HEAD`. O registro associa os arquivos a `trading-ui`. Há mudanças locais independentes em Strategy Health e na matriz de validação. O ensaio de interface usa transporte simulado e não depende das contas locais.

Para detectar regressão, selecione uma posição e filtre a tabela. Ao voltar a Field, as cinco ligações devem persistir, inclusive com a aba CLOSED selecionada em Details. Confira o encerramento de uma posição diferente da selecionada, o recibo na Wallet e o campo vazio. Os testes verificam os limites fixos de +50% e −30%, a tecla Espaço sem função de pausa e o movimento reduzido do sistema com preferências antigas no navegador. Após integrar, observe se o desenho continua encostado no topo da área livre e se o número de ligações acompanha as posições visíveis. Para reverter, restaure somente a revisão de interface e seus testes. Não há migração de dados, ordens ou proteções.

## Fechamento manual a mercado na BingX · 14 de dezembro de 2026

Referência do executor em `e5227f5464f5b85473ed912a7f673143ea3f029d`, com as mudanças locais anteriores do Flow preservadas. A captura mostrava `open`, quantidade executada zero e dados desatualizados. Ela não comprova o resultado da ordem real. A reprodução usa SQLite temporário, uma posição do Monitor, o transporte simulado do executor e o controle de versão de `PrivateStream` sem conexão externa. O relógio começa em `100 * BAR - 500` ms. Durante o envio da saída, o teste avança 100 ms e entrega um evento privado antes da resposta.

| Resposta simulada da corretora | Primeiro ciclo anterior | Primeiro ciclo corrigido |
| --- | --- | --- |
| Execução integral | STALE, posição aberta | `filled`, sem posição aberta |
| Execução parcial | STALE, quantidade anterior | `partial`, saldo da posição preservado |
| Só notificação, sem execução | STALE, posição aberta | `open`, posição aberta |

Nas três comparações houve um envio de saída por cenário, inclusive ao rodar o ciclo seguinte. A primeira divergência ocorre quando o evento invalida a leitura anterior ao envio. Com fechamento manual a mercado pendente e stream ativo, o executor tenta mais uma conciliação no mesmo ciclo. Verifica identidade, posições, ordens e execuções. Não repete envios, cancelamentos nem a rotina de saídas e deixa a avaliação dos sinais para o próximo ciclo. Nova mudança durante a conferência, desconexão ou identidade divergente mantêm o erro e o bloqueio de entradas. O teste de ordem limitada conserva o intervalo normal.

Para reproduzir, execute `npm run validate -- plan --base HEAD`, `python3 -B -m unittest execution.tests.test_position_close` e `python3 -B -m validation run --base HEAD`. O registro comum inclui esse módulo na verificação `manual`. Para a interface, execute `tests/flow.browser.mjs` na compilação de teste conforme a seção de reprodução. O cenário `marketClose` suspende a consulta periódica e verifica até três leituras adicionais do serviço **local** em 1, 2 e 3 segundos. A confirmação encerra a espera. A visualização do fechamento depende do evento confirmado e das janelas visíveis. A recuperação de dados antigos não recria o voo.

Após integrar, acompanhe a frequência de STALE, o tempo até a confirmação, falhas de leitura da corretora e a correspondência entre saída, quantidade restante e saldo. Verifique se há um único envio por pedido. A simulação não mede latência real ou desempenho econômico. A reversão consiste em restaurar apenas a lógica desta revisão no executor e na interface durante uma atualização controlada, preservando banco, histórico, ordens, proteções e demais alterações locais. Nenhuma migração é necessária.

## Filamento por posição · 14 de dezembro de 2026

Referência local em `e5227f5464f5b85473ed912a7f673143ea3f029d` com a alternância Field/Details e os ajustes anteriores da Wallet já aplicados. Com uma posição simulada do Monitor e Wallet lado a lado, a referência desenhava cinco curvas ciano. O contador de ligações indicava uma em ambas as versões. A verificação em Canvas contou os traços por quadro e confirmou uma única curva na candidata. A retirada do rodapé liberou 34 px para o corpo da Wallet no ensaio de 1920 × 638, DPR 1, com Chrome headless 159.0.8154.58.

Para reproduzir, compile em modo `test` e execute `tests/flow.browser.mjs` conforme a seção de reprodução. O teste amostra os pixels da ligação com uma única posição aberta enquanto o mesmo lote passa de perda a ganho e volta a perda. Os testes `magneticField.test.ts` e `fieldRenderer.test.ts` cobrem o número de curvas, as origens, zero, dado inválido e atualização sem ROI. O fechamento continua visível ao passar o ponteiro no status e disponível para leitores de tela. O teste verifica o texto e a ausência do rodapé antes e depois do fechamento.

Após integrar, compare a cor com o PnL em aberto da linha correspondente, sobretudo quando a Wallet tiver PnL de 24 horas de sinal oposto. Confira se a última confirmação muda ao trocar de conta. Para reverter, restaure apenas a passagem do PnL ao desenho, a curva e a apresentação do recibo desta revisão. Preserve a seleção de vistas, o histórico, as ordens e as proteções.

## Alternância de Positions · 14 de dezembro de 2026

A referência local foi `e5227f5464f5b85473ed912a7f673143ea3f029d` com os ajustes anteriores da Wallet já aplicados. O escopo é visual. A seleção alimenta o registro e a constelação, e a Wallet consulta apenas os núcleos visíveis para iniciar voos. A projeção, o relógio de reconciliação, as unidades, os destinos e as confirmações de execução permanecem iguais.

Para compilar essa referência na árvore atual, siga a [reprodução](#reprodução) e substitua o passo de `git archive` pelo comando abaixo. A versão antiga de `ExecutionField.tsx` depende de `FlowMotionContext`, exportado por `FlowWindows.tsx` na mesma revisão.

```sh
git archive e5227f5464f5b85473ed912a7f673143ea3f029d \
  src/flow/FlowWindows.tsx src/flow/positions src/flow/wallet/WalletMagnet.tsx | tar -x -C "$work/before"
```

Os demais arquivos vêm da árvore de trabalho. Para comparar medições, registre as revisões e os ajustes locais da Wallet usados nos dois lados. Use `--quick` nas duas chamadas do navegador para omitir o ensaio prolongado de arraste e memória.

Com cinco posições simuladas no layout inicial de 1440 × 720, DPR 1, o retângulo de desenho (`field` no JSON) passou de 590,61 × 113 para 870 × 155 pixels CSS. Os dois ensaios usaram a mesma dimensão de janela. As imagens `initial`, `details`, `focused-field`, `focused-details` e `narrow-details` permitem conferir o encaixe, o foco e a largura reduzida.

Para detectar regressões, selecione uma linha em **Details**, volte a **Field** e confira o destaque do contrato. O teste atual verifica cinco ligações com cinco posições abertas, uma com uma posição aberta e zero em **Details**. Confere também busca, seleção pelo núcleo, histórico, navegação pelo aviso, posição final encerrada em Paper e ausência de escrita no executor. Após integrar, acompanhe a correspondência entre seleção e contrato, a volta das ligações e eventuais voos repetidos após trocar de vista. Para reverter, restaure apenas os ajustes de Positions e do ponto de partida em WalletMagnet, preservando o layout, os registros, as ordens e as proteções.

## Referência da evolução anterior

Comparação local de 13 de dezembro de 2026. Referência do Flow em `1e4eabe16164eee744e00f626d60842cb95f125b`. A compilação anterior foi feita antes das alterações do Flow, com os demais arquivos locais já presentes. A candidata usa a mesma árvore com as alterações de interface. O plano de entrega inclui também alterações locais anteriores no console, em System, no empacotamento e na validação. O inventário exclui os arquivos privados. Nenhuma conta, campanha, estratégia, ordem ou serviço foi alterado.

## Contratos e regressões

- O observador já compara reconciliações por conta e por horário. O instantâneo do patrimônio acompanha agora a mesma projeção aceita por Positions. Nas duas compilações, após confirmar 80 USDT foi entregue uma resposta dez milissegundos mais antiga informando 7 USDT. A Wallet anterior exibiu 7,00. A candidata manteve 80,00. O teste de navegador grava esse valor em `regression`. A barra superior mantém seu caminho de leitura independente.
- O evento de fechamento precisa ser incremental e vinculado ao lote encerrado. O executor usa aritmética decimal para confirmar quantidade remanescente zero e publica a quantidade original no registro fechado. Paper exige o vínculo entre trade e fill. A geração visual muda com a montagem da assinatura. O recibo e os valores existem mesmo sem Canvas. Custos e reduções anteriores entram somente pelo PnL líquido publicado. Nenhuma interpolação é enviada a outros consumidores.
- A projeção também alimenta o detalhe, a tabela, os avisos e System. A fila e as coordenadas ficam na camada visual. As verificações de `risk-ui` incluem observação, projeção, geometrias, fontes do saldo, fila e renderização. O teste de navegador separado cobre os painéis reais, com HTTP interceptado, relógio de eventos sintético iniciado dez segundos antes da carga e incrementado em milissegundos, relógio monotônico do navegador para os efeitos, qualidade automática, movimento reduzido, foco, troca do vínculo de conta, seleção de posição, Paper e Canvas indisponível.

## Medição local

Linux, Node 22.22.1, npm 9.2.0, Python 3.14.4, React 18.3.1, Vite 7.3.8, Playwright 1.65.1 e Chrome headless 159.0.8154.58. Duas execuções sequenciais, uma por versão. Mesma máquina, 1440 × 720, DPR 1, Wallet de 540 × 278 em layout v5 salvo, cinco posições fictícias e cinco painéis, incluindo Signals e Executions. O teste aciona o callback de leitura da interface com respostas locais. Os dois primeiros fechamentos individuais têm resultado e variação patrimonial de sinais opostos. O lote seguinte coincide com arraste e redimensionamento da Wallet flutuante.

| Cenário | Versão | Quadros | JS p50 / p95 (ms) | Intervalo p50 / p95 (ms) | Commits React | Tarefas longas |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Repouso | Anterior | 108 | 0,9 / 1,6 | 16,7 / 16,7 | 0 | 0 |
| Repouso | Candidata | 108 | 0,8 / 1,6 | 16,7 / 16,8 | 0 | 0 |
| Impactos | Anterior | 253 | 0,8 / 1,6 | 16,7 / 16,8 | 10 | 0 |
| Impactos | Candidata | 240 | 1,2 / 2,0 | 16,7 / 16,7 | 7 | 0 |
| Arraste e tamanho | Anterior | 119 | 1,2 / 1,7 | 16,7 / 16,7 | 92 | 0 |
| Arraste e tamanho | Candidata | 119 | 1,8 / 2,3 | 16,7 / 16,7 | 91 | 0 |

O JS soma os callbacks de `requestAnimationFrame` por quadro da página, inclusive chamadas que pulam o desenho. O intervalo mede a cadência dos callbacks. O tempo entre o clique e o próximo callback, em dez amostras na fase de arraste, foi de 12,4 / 13,8 ms antes e 11,0 / 12,1 ms depois (p50 / p95). O heap JS após coleta de lixo passou de 5.904.896 para 6.440.900 bytes na referência e de 6.115.760 para 6.730.044 bytes na candidata, em 100 ciclos acelerados de abertura e fechamento. Ao final havia uma única camada magnética, nenhum voo e 101,1012 USDT, mesmo valor exibido em Off. O custo de JS durante os efeitos aumentou. Uma amostra não demonstra estabilidade de memória ou desempenho em outros equipamentos. Composição, GPU e apresentação física ficam fora da medição.

Sem layout salvo, a candidata mediu 540 × 278 a 1440 × 720 e 653 × 297 a 1920 × 930. A 360 × 780, a Wallet usou 350 × 405 em coluna. As três medições não apresentaram rolagem interna da Wallet com os valores ensaiados. A mesa estreita tem rolagem vertical e o registro de Positions pode exigir rolagem ou foco.

## Reprodução

Use as dependências locais e indique em `PLAYWRIGHT_MODULE` o caminho absoluto do módulo Playwright caso não esteja instalado no projeto. Ajuste `CHROME_PATH` ao executável local. O modo de compilação `test` evita carregar configurações do ambiente. O ensaio usa perfil descartável e dispensa servidor.

O [editor de pesquisa](../../src/research/ResearchEditor.tsx) importa o [exemplo Paper](../exemplos/paper-bybit-v6a-cripto-acoes-2000-usdt.txt) como texto. A cópia de referência precisa manter esse caminho relativo para o Vite compilar a aplicação.

```sh
mkdir -p .state/validation
work=$(mktemp -d .state/validation/flow.XXXXXXXX)
export CHROME_PATH=/usr/bin/google-chrome
npm run validate -- plan --base HEAD
npm run typecheck
npm test
npm run validate:matrix
mkdir "$work/before"
cp -R src public index.html vite.config.ts tsconfig.json package.json "$work/before/"
cp --parents docs/exemplos/paper-bybit-v6a-cripto-acoes-2000-usdt.txt "$work/before/"
git archive 1e4eabe16164eee744e00f626d60842cb95f125b src/flow src/shell/App.tsx | tar -x -C "$work/before"
ln -s "$PWD/node_modules" "$work/before/node_modules"
node_modules/.bin/vite build "$work/before" --mode test
node_modules/.bin/vite build --mode test --outDir "$work/next"
FLOW_REPORT="$work/base-evidence" node tests/flow.browser.mjs "$work/before/dist" --baseline
FLOW_REPORT="$work/next-evidence" node tests/flow.browser.mjs "$work/next"
python3 -B packaging/macos/build_zip.py --output "$work/candidate.zip"
python3 -B -m validation run --base HEAD --archive "$work/candidate.zip"
```

Os JSONs de navegador e as capturas ficam nos dois diretórios de evidência. O relatório sanitizado do validador fica em `.state/validation/v1/`. Consulte o resultado técnico separado da observação operacional. Benefício econômico não se aplica a essa mudança de apresentação. A simulação não atesta uma instalação nem autoriza operação.

Após integrar, observe divergências entre recibo, CLOSED e saldo confirmado após a transição, pulsos repetidos após reconexão, contagem de camadas e latência de interação. Para reduzir o movimento use a preferência de acessibilidade do sistema. Para reverter a interface, recupere apenas a versão anterior da alteração do Flow e sua chamada na shell, mantendo o layout v5, o histórico de validação, o executor, as ordens abertas e as proteções.
