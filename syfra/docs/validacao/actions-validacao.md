# Actions na mesa Research

[Documentação](../README.md#validação) · Validação

## Uso

- **Operação** mostra a seleção de conta ou carteira, a campanha do controlador, a revisão, o período fora da amostra (OOS) e o estado de cada serviço. Abra a linha da campanha para conferir identificadores, período e último comando. O OOS fica oculto se nem o perfil nem os dados da mesma campanha trouxerem o valor.
- **Pausar Factory** mantém o Monitor de sinais. **Pausar Factory + Paper** também suspende novas entradas simuladas. **Pausar Monitor** permite revisar os métodos compatíveis antes de retomar. **Encerrar campanha** pede confirmação e preserva a gestão das posições abertas. Iniciar um executor e autorizar entradas live são ações distintas.
- **Pesquisa** reúne novo pedido, campanhas salvas, recibo, perfil, relatórios e evidências. O período Paper usa o perfil padrão e 30 dias UTC completos, com confirmação própria. Os dados de uma carteira diferente ficam fora do recibo.
- **Replay** usa apenas as avaliações gravadas da campanha selecionada. Um avanço manual pausa a reprodução. Voltar ao local repõe a visão de operação. Os serviços podem continuar trabalhando durante o replay.
- Use as setas, Home e End nas abas. Esc fecha o diálogo de evidências. Em caso de envio sem confirmação, o reenvio reaproveita a mesma requisição. Descartar a tentativa local não cancela um comando recebido pelo controlador.

## Mesas vazias e replay de campanha

Em 21/12/2026, a referência `1ddf272` ainda abria três gráficos de demonstração em Market e oferecia avaliações inventadas em Research. O [teste de navegador](../../tests/actions.browser.mjs) abre Market e Macro com preferências antigas, verifica o título **Workspace** e o catálogo do launcher e abre Actions pelo console. Com respostas locais de teste, verifica a ausência da demonstração e o avanço manual na gravação. Também cobre campanha divergente, gravação vazia, avaliação inválida e ausência de comandos enviados durante o replay.

Para conferir a interface, compare [Market](../preview/workspace-1366.png) e o [launcher](../preview/launcher.png) com as capturas offline, sem dados de conta. Se os gráficos voltarem ou uma gravação indisponível gerar avaliações, reveja a montagem da mesa e a origem do replay. Para reverter a alteração, recupere a revisão anterior da interface e recompile. Preserve o histórico do navegador, as campanhas, os dados de conta e os serviços.

## Escopo da comparação original

Verificação em Linux em 17/12/2026, com referência Git `595852a9e66310878d3a224cd81b014f34f02198`. O build anterior preservou as edições locais existentes antes da intervenção. A árvore incluía trabalho simultâneo em pesquisa, Sweep, System e validação. Os resultados de Actions comparam os mesmos dados simulados nos dois builds. Não houve mudanças em estratégia, custos, saldo, autorizações, execução de ordens ou serviços.

O controlador e o destino selecionado alimentam `src/strategies/control`. O feed em `src/strategies/data` fornece campanha e gravação para Factory, Monitor e Setup. O recibo em `src/research` usa a requisição, o destino e a carteira correspondente. O launcher aponta para Actions na mesa existente `2:research`. O painel e o teste de navegador estão registrados em `console`. O registro também identifica `trading-ui` e `orbit` como afetados.

| Caso reproduzido | Antes | Resultado esperado e verificado |
|---|---|---|
| Interromper o envio de pausa do Monitor trocando de mesa | Botões bloqueados sem reenvio | Reenvio disponível na carteira original, mesmo corpo, ID e revisão |
| Iniciar demonstração com pedido local | Recibo local sobre a demonstração | Dados simulados isolados e nenhuma escrita durante o replay |
| Avançar uma avaliação com reprodução ativa | O relógio continuava avançando | A avaliação escolhida continua visível após 2,05 s, intervalo automático de 1,9 s |
| Perfil sem OOS e campanha com 180 dias | Exibia 30 dias | Exibe 180 dias |
| Capacidades BingX presentes em Paper | Métodos incompatíveis oferecidos | Editor Paper sem FOK nem proteção live |

## Reprodução offline

Node 22.22.1, npm 9.2.0, Python 3.14.4, TypeScript 5.9.3, Vite 7.3.8, Vitest 4.1.12, Playwright 1.65.1 e Chrome 159.0.8154.107. Os testes usam perfil descartável e interceptação de rede para todas as rotas. A campanha de teste usa 14/11/2026 às 19h UTC, o navegador usa America/Sao_Paulo e o período termina na data UTC corrente. Configure `PLAYWRIGHT_MODULE` e `CHROME_PATH` para as instalações locais se necessário.

```sh
mkdir -p .state/validation
export TMPDIR="$PWD/.state" QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
out=$(mktemp -d .state/validation/actions.XXXXXXXX)
npm run validate -- plan --base HEAD
npm run typecheck
node_modules/.bin/vitest run --pool=threads --maxWorkers=3 --dir src
node_modules/.bin/vite build --mode test --outDir "$out/bundle"
FACTORY_REPORT="$out/actions" node tests/actions.browser.mjs "$out/bundle"
FACTORY_REPORT="$out/factory" node tests/factory.browser.mjs "$out/bundle"
printf '%s\n' '{"schema":1,"kind":"development","base":{},"candidate":{},"declared":{"console":["visual","destination"],"trading-ui":["visual"],"orbit":["visual"]}}' > "$out/scope.json"
python3 -B -m validation run --change "$out/scope.json" --fresh --json > "$out/validated.json"
```

Para repetir a comparação, execute o teste atual com o diretório do build anterior e a opção `--baseline`. Confira no JSON os indicadores `localReceiptDuringDemo`, `playingAfterStep` e `locked`. Os três eram verdadeiros. O teste da candidata verifica diretamente o comportamento corrigido e falha se houver regressão.

## Evidências e limites

- Tipos, build e 484 testes em 65 arquivos passaram. O Vite manteve o aviso de tamanho do pacote principal. O SHA-256 do JavaScript principal passou de `657c0daa484a1c7ae45d3edda563640aac806dd1cfb3097d471ac122176f7394` para `56462fa2da00f85870fa8d0750e9db01343054fd69e6005ee60f16e447208b53`.
- Chrome verificou as três abas nas larguras 320, 430, 520, 665 e 1024 px sem transbordamento horizontal. No mosaico de 1440 × 810 px, a área de operação de 775 × 214 px acomodou integralmente os estados normais Paper e Live simulados. Avisos, edição, recibos e janelas estreitas admitem rolagem interna. O teste do Factory percorreu 33, 128 e 510 estratégias.
- O teste inclui troca de revisão durante a confirmação, erro HTTP, carteira divergente, métodos inválidos, período UTC, confirmação e cancelamento, resposta 202 malformada, gravação vazia, inválida ou de outra campanha, foco e navegação por teclado.
- O plano global também abrange intervenções simultâneas e aponta falta de pares das versões efetivas para os componentes quantitativos. A verificação dirigida abaixo cobre Actions e seus consumidores.

O registro local em `.state/validation/v1/8134b70442284e5b3d257a78f268d0f3e9d0790b99fb8fe9d6baa82dace7f748.json` tem ID `8134b70442284e5b3d257a78f268d0f3e9d0790b99fb8fe9d6baa82dace7f748` e hash de resultado `d0310ca0d3400fcb1059f50c83a50d2e2a1f4c45652aba902508751435687015`. O registro dirigido aprovou dez verificações, incluindo destino, controle de conta, recuperação, renderização, risco e integridade. A preservação operacional permanece sem observações. Efeito quantitativo e evidência econômica não se aplicam à intervenção de interface. Nenhuma ação financeira foi autorizada. A primeira execução do registro, durante alterações concorrentes, terminou sem atestado e foi descartada.

## Observação e reversão

Após integrar, confira a cada troca de destino ou revisão se a campanha visível corresponde ao controlador. Observe se há comandos duplicados, se o reenvio preserva o ID, se a altura muda entre abas ou se há recibos locais durante replay. Na primeira divergência, preserve o pedido e confira o estado no controlador antes de repetir qualquer comando. Para reverter, restaure somente as alterações de interface e testes de Actions sobre a versão anterior, preservando os demais trabalhos locais. Mantenha o histórico, armazenamento da sessão, ordens, posições, proteções e serviços intactos.

## Editor de pesquisa aberto por Actions ou pelo console

Em 18/12/2026, a comparação usou `HEAD e15fc59991e75cf40dec8d4d4c99dc1816d2f44e` e a árvore local, incluindo alterações ainda sem commit. O build inicial já continha o seletor de ações. Durante o trabalho ele recebeu novas classes TradFi. O editor usa os campos e exemplos dessa versão, sem alterar a geração de sinais, as regras de autorização ou os métodos de envio. O registro associa `ResearchEditor`, `useResearch`, os formulários e o teste de navegador a `console`. Actions, a barra de comandos, as campanhas salvas e os recibos compartilham a sessão. A seleção da barra superior continua fornecendo o destino.

Para reproduzir, use o ambiente Linux e os comandos de compilação e testes da seção de reprodução offline acima. As versões são as mesmas, com QuantInsight Lite em `../quantinsight-lite`. Use o navegador em perfil temporário, com rede interceptada pelo teste. O controlador simulado está na revisão 7, com carteira Paper `sim` e uma conta BingX VST fictícia. O relógio dos eventos é 14/11/2026 às 19h UTC. O navegador usa America/Sao_Paulo.

```sh
FACTORY_REPORT="$out/editor" node tests/actions.browser.mjs "$out/bundle" --editor
printf '%s\n' '{"schema":1,"kind":"development","base":{},"candidate":{},"declared":{"console":["visual","destination"]}}' > "$out/editor.json"
python3 -B -m validation run --change "$out/editor.json" --fresh --json > "$out/editor-report.json"
```

Para comparar com o build anterior, passe o diretório desse build ao mesmo teste com `--editor --baseline` e escolha outra pasta para `FACTORY_REPORT`. Confira as capturas e `report.json`. Os hashes SHA-256 dos arquivos JavaScript principais foram `7931e6dfe7050ed634b97d9dd9a7db352aaadfd7f718ab9257938a8bd58135b4` e `934f2753e9672a2f53daf03dfe616bc287a7f3c0eae92ef918892cf499593730`, respectivamente.

| Verificação | Referência local | Editor atualizado |
|---|---|---|
| Abrir sem tese | 1.327 caracteres de exemplo no campo vazio | Orientação curta e contador zerado. Inserir exemplo exige ação explícita |
| Abrir os ajustes de mercado a 665 px | Envio fora da área visível | Envio visível no rodapé e campos em duas colunas |
| Consultar campanhas ou recibo e voltar | Rascunho apagado nos dois caminhos | Texto, acentos e quebra de linha preservados |
| Preencher um esclarecimento e voltar à tese | Um campo de estado compartilhado | Resposta enviada com o ID original e próxima tese preservada |

Tipos, build, 499 testes em 66 arquivos, o roteiro de Actions e o do editor passaram. O Vite sinalizou tamanho do pacote principal acima de 500 kB. O Chrome 159 verificou telas de 320 × 580 a 1280 × 800 px e a janela de 665 × 616 px. O roteiro cobre também confirmação de substituição, revisão e remoção de ajustes, destinos divergentes, limite UTF-8 de 12.000 e 4.000 bytes, composição de texto, repetição de tecla, cancelamento de CPU, Databank e isolamento entre Paper e Live. As quatro requisições de pesquisa foram interceptadas em Paper.

O relatório sanitizado `ee4abd4afd82a140e0c0906f7fb8b6ad46ac813d5d16537aab1388cced7fd2d3` registrou aprovação em admissão de conta, renderização, destino e integridade. A preservação operacional continua sem observações. Uma execução sem atestado e uma suíte iniciada durante alterações simultâneas no relatório TradFi foram repetidas após a atualização dos arquivos. O plano global ainda exige pares quantitativos de outras intervenções. Os novos arquivos de referência e do worker BingX, o teste e o conjunto de dados TradFi pertencem à integração de perpétuos TradFi em andamento. Sua classificação no registro é separada da validação do editor. Resultado quantitativo e evidência econômica não se aplicam à mudança de interface. A validação não autoriza operação.

Ao integrar, troque de seção com uma tese não enviada e verifique o destino, o texto recuperado e a ausência de envios. Confira também a visibilidade do rodapé com um painel expandido. Para reverter, retire apenas as alterações do editor, da sessão, dos formulários, dos estilos e dos testes deste lote. Preserve as alterações paralelas de TradFi, o armazenamento, os recibos, os serviços, as campanhas, as ordens e as proteções.
