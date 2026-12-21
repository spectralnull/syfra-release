# Positions :: constellation field

[Documentação](../README.md#operação) · Operação

[Positions](#organização-e-uso) · [Wallet](#wallet--net-telemetry) · [Fechamento pelo NET](#fechar-pelo-net-em-3flow) · [Interpretação](#como-ler-a-constelação) · [Fontes](#fontes-e-limites-dos-números)

Abra **3:flow** com `Alt+3`, pelo launcher ou com `open positions`. A janela mostra a exposição da carteira ou conta selecionada na topbar. Quando a carteira está vazia, o registro exibe zero posições e o campo fica vazio.

## Organização e uso

As mesas seguem a ordem **1:market**, **2:research**, **3:flow**, **4:macro**, **5:system**. Factory, Monitor, Setup e Actions ficam em Research. Em Flow, o layout inicial abre Positions, Wallet, Signals e Manual trading. `open wallet` abre a telemetria da conta live ou da carteira Paper. Use `open signals` para acompanhar as oportunidades da campanha e `open executions` para consultar os registros da conta. O comando `open orders` abre a subaba **Orders** em Executions. Os controles da moldura permitem flutuar, focar, encaixar e fechar cada janela. Ao restaurar um layout com a antiga janela Orders aberta, o syfra disponibiliza as ordens em Executions. O layout fica em `syfra.flow-layout.v5`. A migração mantém foco, janelas abertas e posições flutuantes. A Wallet acompanha a visibilidade inicial de Positions e pode ser fechada ou reaberta separadamente. `layout reset` restaura o padrão da mesa atual.

1. Confira o ambiente, a corretora de execução e a conta na barra de Positions. Na topbar, **Realized P&L** e **Open P&L** mostram, em USDT, o resultado realizado e o resultado das posições abertas da conta selecionada. A coleta de sinais de pesquisa continua usando a Bybit em todos os modos.
2. **Field** abre por padrão e sempre mostra todas as posições abertas. Clique em um núcleo para destacá-lo e alterne para **Details** para consultar a mesma posição. O campo gira automaticamente. As setas percorrem os núcleos. Home e End selecionam o primeiro e o último.
3. **Details** reúne o detalhe e a tabela. Escolha **OPEN** ou **CLOSED**. Os contadores indicam registros disponíveis no recorte publicado. Filtre por contrato ou estratégia, ordene pelos cabeçalhos e percorra até oito linhas por página. A seleção de uma linha aberta destaca o núcleo correspondente ao voltar a **Field**. A busca limita apenas a tabela.
4. Em **Details**, **Fechar posição** permite revisar o fechamento de uma posição live conciliada a mercado ou por limite. Na barra inferior, **Latest account fill** mostra o fill mais recente da conta. Em paper, **Latest position fill** mostra o último fill vinculado à carteira.

Quando a posição selecionada fecha, **Field** continua mostrando a carteira aberta e **Details** acompanha o registro em **CLOSED**. A troca de vista preserva a aba e a busca. Selecionar outro núcleo abre seu registro em **OPEN** ao voltar a **Details** e limpa a busca se ela excluía essa posição. Ao trocar de lote ou página, a janela traz o contrato e a linha selecionada para a área visível.

O aviso **[FLOW]** na linha de comandos identifica abertura ou encerramento. Clique nele para abrir **Details** no registro correspondente, inclusive a partir de Research. O botão de fechar dispensa o aviso e mantém a mesa atual.

## Wallet :: net telemetry

Use `open wallet` para acompanhar a conta live ou carteira Paper selecionada em USDT. A Wallet compacta aparece em layouts novos. Layouts salvos mantêm suas divisórias. Arraste a divisória para aumentar a janela ou use o foco da moldura. Em janelas estreitas, o NET fica acima dos valores. Passe o ponteiro sobre os números para consultar a precisão disponível. A hora é UTC.

Quando as bordas das janelas chegam a até 112 px uma da outra, **um filamento por posição visível** liga cada nó em **Field** ao núcleo da Wallet. A ligação se solta a partir de 148 px. A seleção de um núcleo mantém as demais ligações. Em **Details**, os filamentos somem e os fechamentos confirmados produzem o impacto diretamente na Wallet. Voltar a **Field** refaz as ligações sem repetir os fechamentos.

O filamento acompanha o **PnL em aberto daquela posição**. Fica verde para ganho, vermelho para perda, azul no zero e cinza se o resultado estiver indisponível. A cor usa o valor antes do arredondamento, inclusive quando falta margem para calcular o ROI. A legenda do nó identifica a origem da posição.

O movimento é automático. A Wallet reduz a frequência em repouso e diminui a qualidade durante sobrecarga. Após dois segundos de desenho leve, recupera a resolução normal. A preferência de movimento reduzido do sistema suspende a animação da constelação, os voos e os impactos.

Em repouso, os filamentos do núcleo NET seguem o **PnL 24h** da conta selecionada. Ficam verdes com resultado positivo, vermelhos com resultado negativo, em azul suave no zero e cinza quando o dado está indisponível. Com o centro encoberto, a parte visível permanece estática e recebe a cor da última leitura.

Passe o ponteiro sobre o status da Wallet, como **LIVE** ou **PAPER**, para ver o horário da atualização e o recibo do último fechamento total confirmado desde a abertura da janela. Leitores de tela anunciam o contrato, a origem, o lado e o resultado líquido da posição.

O nó visível se comprime por 145 ms e voa por 770 ms até o NET. A onda fica dentro da Wallet por 990 ms. Ganhos expandem o núcleo em verde e perdas o contraem em vermelho. O resultado zero usa azul. Sem PnL líquido confirmado o efeito é cinza e o resultado aparece como **N/A**, inclusive quando já há um valor bruto. A cor volta ao PnL de 24h após o impacto.

Se a origem estiver oculta, o impacto ocorre no próprio NET. Quando o destino fica oculto, os efeitos são cancelados. Reduções parciais, hidratação, recuperação da conexão e replay ficam fora dessa sequência. Em lote, até duas transferências podem aguardar chegada, com intervalo mínimo de 350 ms e até quatro efeitos ativos. O limite só descarta animações. A tabela e o recibo acompanham as confirmações. A Wallet interpola o texto do patrimônio por até 470 ms entre saldos confirmados, sem somar o resultado da posição. O saldo pode cair mesmo durante um impacto verde.

**Total equity**, **Available** e **Cumulative PnL** vêm da conta na corretora. **Margin** soma a margem inicial das posições líquidas abertas. **PnL 24h** soma o resultado realizado dos fills registrados nas 24 horas anteriores ao snapshot, desconta taxas e inclui funding registrado. **Monitor · 24h** e **Manual · 24h** mostram os fills atribuídos à origem da posição, após taxas. O funding por contrato sem vínculo individual e as operações de origem externa entram somente no total. Uma métrica indisponível aparece como **N/A**.

Em Paper, o Monitor fornece patrimônio, margem disponível, margem reservada e resultado realizado acumulado. O snapshot não fornece os totais consolidados de 24h. Esses três campos ficam em **N/A** e o NET em repouso fica cinza. [Reprodução offline e medições](../validacao/flow-wallet-validacao.md).

## Fechar pelo NET em 3:flow

Mantenha **Positions → Field** e **Wallet** visíveis. Arraste o núcleo de uma posição aberta até o centro do NET. O anel se completa após 450 ms contínuos dentro do alvo. Sair reinicia a contagem. Soltar antes disso, soltar fora do alvo ou apertar Esc cancela o gesto. A atração e o filamento são apenas visuais.

Com o teclado, selecione o núcleo pelas setas. Sem destaque no campo, o primeiro Enter apenas seleciona o primeiro lote. Confira o contrato e o lado no rodapé. Com o núcleo selecionado, pressione Enter para levá-lo ao NET e espere o aviso. Pressione Enter novamente para concluir o gesto. Em **Paper**, concluir solicita imediatamente a saída integral a mercado. Em **Live**, confira conta, ambiente, contrato, lado e quantidade na Wallet. O foco começa em Cancelar. Use Tab e **Confirmar Live** para solicitar a redução. Os controles de Details permanecem disponíveis.

O filamento, o PnL e o ROI do núcleo em movimento acompanham as leituras do mesmo lote. Quando falta espaço junto ao núcleo, a legenda volta à célula de origem para manter a identificação da conta e a revisão legíveis.

A solicitação cobre a quantidade inteira do lote identificado, inclusive quando o saldo da corretora agrega outros lotes. Uma mudança de exposição durante a revisão invalida a intenção. A conta precisa publicar posição conciliada, uma referência de fechamento e suporte do executor ao NET. Paper confere carteira, revisão, contrato, lado, abertura, estratégia, campanha e quantidade dentro da transação. Live revalida a referência com a posição da corretora antes do envio reduce-only. Não há tentativa automática após timeout.

**CLOSING** indica que a conciliação está pendente. Rejeições definitivas aparecem em âmbar. Uma redução parcial mantém a exposição residual. Somente um fechamento integral confirmado e vinculado à solicitação inicia a absorção. O resultado líquido relativo à equity controla a intensidade limitada. Cinza indica resultado indisponível. A Wallet usa o patrimônio publicado. Stops, limites e outras saídas independentes mantêm o meteoro habitual. Uma reconexão atualiza o saldo sem reproduzir impactos antigos.

Em Details, a origem do lote permanece Monitor ou Manual. A intervenção aparece como `USER / MARKET / NET_DRAG` no motivo do fechamento atribuído. O executor vincula o ticket ao lote e ao fill final. No Paper, grava a intervenção na ordem, no fill e no trade. A conciliação invalida sinais antigos do contrato até o instante da redução e preserva sinais posteriores.

## Como ler a constelação

Cada corpo corresponde a uma posição aberta identificada. A área do contorno representa o nocional absoluto em USDT. Uma exposição quatro vezes maior tem o dobro do raio. Alterações somente de ROI preservam o contorno.

| ROI observado | Aparência |
| --- | --- |
| Indisponível | Corpo cinza e valor **N/A**. |
| Próximo de zero | Filamentos neutros. |
| Positivo ou negativo | Tons verdes ou avermelhados, respectivamente. |
| Acima de +50% | Coroa externa ao redor dos filamentos. |
| Abaixo de −30% | Os filamentos se contraem dentro do contorno, com pulsos em direção ao centro. |

Os limites visuais são fixos. O campo ignora preferências de animação e de ROI salvas por versões anteriores. A mudança de cor e movimento é gradual. Uma faixa de histerese impede que pequenas oscilações junto ao limite fiquem alternando o estado. Esses efeitos descrevem o ROI observado. Liquidação e execução de ordens são eventos distintos, registrados pelas suas próprias fontes.

O ROI aberto usa o PnL não realizado dividido pela margem inicial atribuível àquela posição, em percentual. Se a margem estiver ausente, zerada ou só houver um valor agregado que não possa ser atribuído, o ROI aparece como **N/A**. O dado exibido na tabela, no detalhe e no desenho vem da mesma projeção.

Quando o Monitor e o Manual Trading dividem um contrato, a janela preserva cada entrada identificada pelos fills e marca a exposição compartilhada. O total da carteira conta o PnL líquido do contrato uma única vez. Uma posição cuja origem não pôde ser determinada exibe **Unattributed**.

A janela informa atrasos na leitura com o estado da sincronização e o horário do último snapshot. A animação reduz a frequência quando outra janela recebe foco e para quando o campo está oculto.

## Fontes e limites dos números

| Origem | O que identifica a posição | O que a janela pode mostrar |
| --- | --- | --- |
| Paper | Carteira, campanha, estratégia, contrato, lado e instante de entrada do Monitor. | O snapshot publicado contém posições, trades e fills. O PnL aberto segue o valor marcado pelo Monitor, incluindo a taxa de entrada e o funding já lançado. Com funding pendente, o PnL líquido encerrado fica indisponível. |
| Live · Bybit ou BingX | Conta, corretora, ambiente e ID de entrada no ledger local. As ordens de redução referenciam a entrada original. | Os fills reconciliados fornecem quantidade, preços médios e horários. A conta da corretora fornece exposição atual, mark, PnL não realizado, margem e alavancagem quando disponíveis. |
| Posição líquida da corretora | Conta, ambiente, contrato, lado e ID nativo quando fornecido. | **Exchange net position** identifica exposição sem vínculo confirmado com estratégia. Duas estratégias no mesmo contrato podem ter entradas distintas. O PnL e a margem agregados só são atribuídos quando há correspondência única. |

As leituras usam o snapshot do Monitor ou a conciliação existente do executor. A projeção live consulta o mesmo ledger SQLite e compara a quantidade e o lado com a posição observada na corretora. O navegador recebe registros e eventos prontos. A atualização de PnL ou a ausência temporária de um registro não é evidência de fill.

- Quantidades seguem a unidade do contrato, preços e resultados monetários são expressos em USDT. A duração de uma posição aberta usa o horário da observação. Para uma encerrada, usa os horários de entrada e saída.
- O recorte live conserva as posições abertas atribuíveis e até 100 encerradas, até 240 eventos recentes e os últimos 32 IDs de ordens e de fills por posição. Em paper, a profundidade depende dos arrays publicados pelo Monitor. **CLOSED [—]** indica que a fonte ainda não expõe esse histórico.
- A taxa precisa estar identificada em USDT. Funding live só pode ser afirmado como zero quando a coleta cobriu a posição encerrada e não há liquidação do contrato nesse período. Um lançamento por contrato sem ID da posição impede atribuição inequívoca. Nesse caso, funding e PnL líquido ficam indisponíveis.
- Risco inicial, múltiplos de R, versão, motivo de saída e níveis planejados dependem de dados vinculados à posição. Campos sem evidência aparecem como **N/A**. O detalhe separa o planejamento da estratégia das ordens registradas em **Executions → Orders**. O snapshot paper atual publica entradas e saídas completas. Ajustes parciais exigem fills vinculados que identifiquem a mudança de quantidade.
- Dados históricos mais completos requerem que o Monitor ou o executor publique esses registros e vínculos. O histórico live por estratégia usa o campo `positionField` da leitura local de `/api/execution`. Em instalações que ainda respondem com o formato anterior, a janela consegue apresentar a exposição líquida disponível.

## Implementação e validação

A projeção dos snapshots fica em `src/flow/positions/projection.ts`. O Canvas e a matemática de layout e estados ficam em `src/flow/positions/visual/`. O renderer desenha a projeção recebida e reutiliza geometria entre quadros. Configurar os estados visuais só altera a apresentação local.

```sh
npm test
npm run build
python3 -B -m unittest discover -s execution/tests
```
