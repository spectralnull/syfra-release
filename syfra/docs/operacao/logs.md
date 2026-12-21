# Logs do Syfra

[Documentação](../README.md#operação) · Operação

O ícone de documento ao lado da engrenagem abre os erros e avisos. Para investigar uma entrada, pesquise o símbolo e confira o horário UTC, a campanha e a conta. **Signals** identifica falhas nos dados da decisão, **Paper** registra o resultado da admissão na carteira simulada e **Execution** mostra as recusas e os erros publicados pelo executor live. Uma estratégia pode aparecer em várias contas.

O coletor também lê erros publicados pelo Factory, pelo Monitor, pelo supervisor, pelo catálogo de contratos e pela pesquisa. Uma ocorrência conserva os identificadores operacionais disponíveis e uma descrição pública do motivo. Estados sem horário próprio usam a hora em que o coletor os observou. Exceções da interface, falhas das consultas e falhas de ações do usuário entram pelo cliente no navegador. Uma falha contínua de consulta corresponde a um incidente até que a leitura se recupere.

Se uma fonte estiver indisponível, a janela identifica a fonte e exibe as entradas que conseguiu ler. Se o coletor parar de responder, a janela indica que o diário pode estar desatualizado. Nos registros do controlador, `worker_transport` indica que o navegador não recebeu resposta HTTP e `worker_supervisor` identifica um problema informado pelo supervisor em uma consulta concluída.

Em **Signals**, uma alteração das zonas durante o candle e a ausência de pivôs conhecidos na abertura podem aparecer juntas. Quando a Bybit informa que a consulta ao candle atingiu o limite de requisições, o diário inclui esse motivo. O syfra também recupera esses detalhes em avisos antigos que ainda tenham o recibo de decisão correspondente no Monitor, preservando o identificador e o horário do aviso.

**Information** em Signals identifica uma avaliação indisponível exclusivamente por ambiguidade das zonas durante o candle ou porque o preço de abertura estava dentro de uma zona. O Monitor mantém a barra inelegível. A ausência de um snapshot de pivôs válido na abertura, ATR ainda em aquecimento ou atrasado, perda do prazo, falha da API e motivos desconhecidos permanecem avisos, inclusive quando acompanham uma ambiguidade. Após a Bybit indicar limite de requisições, o log distingue uma solicitação recusada de outra adiada na fila pelo mesmo limite. Resultados antigos de ausência de setup ficam como informação quando o recibo original confirma esse motivo em ambos os lados.

Uma ausência de resposta HTTP do diário aparece como `diagnostics_transport`. O código `diagnostics_service` indica uma resposta HTTP de falha ou dados de formato inválido. O código `diagnostics_collector` identifica a indisponibilidade do coletor detectada pelo servidor.

Em **Execution**, pesquise a rota da consulta para localizar um `account_error` da BingX, por exemplo `GET /openApi/swap/v3/user/balance`. O código de futuros `109400` indica rejeição de parâmetros. Quando a resposta identifica um problema com o timestamp ou a janela de validade, o diário mostra a categoria correspondente. Uma resposta genérica permanece como `invalid request parameters`. O código `100421` identifica timestamp ausente ou incompatível. Falhas de transporte distinguem timeout, DNS, TLS, conexão e protocolo HTTP quando a causa está disponível. O diário preserva apenas a rota e o motivo público. Os registros históricos conservam o detalhe disponível na época. [Códigos da API BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/references/error-codes.md).

Em **Execution**, `private_stream_unavailable` indica que o executor suspendeu a admissão de entradas na BingX. Em caso de silêncio, ele sonda o WebSocket após 9 segundos. Se o heartbeat privado continuar ausente aos 18 segundos, o executor reconecta. O motivo no diário informa quando o transporte respondeu à sonda, mas o fluxo privado continuou silencioso. A retomada exige uma mensagem da sessão e uma conciliação da conta via REST. Um sinal interrompido antes da reserva de ordem pode ser reavaliado enquanto estiver válido.

`signal_outbox_locked` indica que a fila de sinais do Monitor continuou ocupada após as tentativas de leitura. Uma leitura interrompida antes da reserva mantém o cursor no mesmo ponto. Se a verificação final falhar depois da reserva, o executor encerra a intenção e registra o motivo na ordem. O coletor de logs libera o banco assim que copia o lote de recibos, antes de gravar o diário. Se o coletor também perder acesso à fila, **Diagnostics** registra `source_unavailable` para Signals.

Em **3:flow → Signals** e **Executions → Activity**, uma recusa por idade da cotação identifica o livro usado como referência ou para execução. `Exchange age` mede o tempo desde o timestamp publicado pela corretora e `receipt age` mede o tempo desde a chegada do livro ao executor. Ambos são expressos em milissegundos no instante da verificação. Uma idade negativa indica que o timestamp está à frente do relógio local. A entrada precisa respeitar tanto esses limites quanto o prazo do recibo. Registros antigos com apenas `Stale market quote.` não contêm as duas medições.

Na BingX, o executor mede o spread entre a melhor compra e a melhor venda no livro da corretora. Acima de **5 bps**, **Logs → Execution** registra o aviso `bingx_spread_advisory` para a tentativa automática ou manual. Quando a campanha também define um máximo de entrada, **Signals** e **Executions → Activity** mostram o spread observado e o teto em caso de recusa. Por exemplo, um spread de 5,5 bps gera aviso e atende a um teto de 6 bps. O teto se aplica apenas a novas entradas do Monitor. Consulte as ordens manuais em **Executions → Orders**.

Logo após autorizar a campanha, `private_stream_connecting` indica que o executor aguarda o stream privado da BingX. `private_stream_resync` indica que o stream mudou durante a leitura da conta. Nessa situação, o executor repete a conciliação antes de admitir novas entradas. A autorização da campanha continua válida. Falhas de identidade, sessão, transporte ou heartbeat aparecem como erros. Exceções inesperadas registram a etapa e a categoria disponíveis.

O código `100410` em `GET /openApi/v1/account/apiPermissions` indica que a BingX limitou a frequência de consultas. O executor e as prévias locais coordenam essas leituras por conta. Ao receber esse código, o syfra aguarda um segundo e repete a consulta de permissões uma vez. O horário da última conciliação indica quando a conta voltou a responder. [Limite da consulta de permissões na BingX](https://github.com/BingX-API/api-ai-skills/blob/main/skills/sub-account/api-reference.md).

Para verificar o impacto sobre uma entrada, abra a barra em **3:flow → Signals → Avaliações**. Um erro de leitura da conta pode atrasar a conciliação e o consumo da fila. O recibo do Monitor mostra se houve sinal. No detalhe da conta live, confira se o sinal foi publicado, se houve decisão e se a ordem recebeu fill. Os horários estão em UTC.

## Diagnóstico do painel local

O painel iniciado por `syfra` verifica mudanças nos arquivos de código a cada 1,5 s, independentemente da cota de observadores inotify do usuário. O Vite ignora os dados em `.state`, os perfis em `.playwright`, os caches e os pacotes de distribuição. Esse intervalo só afeta a atualização do código. Os sinais e a conciliação mantêm seus próprios relógios.

Se Flow mostrar **STALE** e os sinais falharem ao mesmo tempo, confira `systemctl --user is-active syfra-terminal.service` e `journalctl --user -u syfra-terminal.service -n 40`. Se o painel tiver saído com `ENOSPC` e `file watchers`, execute `syfra` para abrir o painel atualizado. Não é preciso reiniciar a execução das contas.

## Coleta e retenção

O servidor local do syfra (`npm run dev` ou `npm run preview`) usa Python 3.11 ou superior e SQLite para consultar os arquivos publicados e os bancos operacionais em modo de leitura. A coleta roda aproximadamente a cada cinco segundos, inclusive com a janela Logs fechada. O histórico do servidor fica em `syfra-diagnostics/journal.sqlite3`, dentro de `SYFRA_STRATEGY_STATE_DIR` (padrão `../zustmme/.state`). As consultas HTTP a `/api/diagnostics` são locais.

Ao final de cada ciclo, o syfra verifica o tamanho do diário SQLite. Acima de **1 GB (1.000.000.000 bytes)**, remove os **500 registros mais antigos**, ordenados pelo horário UTC e, nos empates, pelo identificador. O SQLite recupera as páginas liberadas. Se o diário ainda exceder o limite, o próximo ciclo remove outro lote. Em tamanho igual ou inferior ao limite, todos os registros são preservados.

A janela carrega as 500 ocorrências mais recentes. **Load older logs** consulta o arquivo completo em páginas de 500, com os filtros selecionados. **Back to latest** volta à atualização automática. O navegador conserva separadamente até 200 ocorrências locais, inclusive após recarregar a página.

Na primeira leitura de cada ledger incremental, o coletor parte das 500 linhas mais recentes e depois retoma pelos cursores gravados. O executor reserva no ledger as 500 transições de falha de conta mais recentes para essa coleta. Assim, o diário consegue registrar o horário da falha mesmo quando a conta já se recuperou na consulta seguinte. Os registros anteriores à atualização conservam o detalhe disponível na época. Quando disponível, o coletor também lê os avisos e erros do journal de usuário das unidades systemd do runtime.

## Ordens Chase do Monitor na BingX

Um erro `monitor_chase_cancel_pending` indica que o executor aguarda a confirmação do cancelamento. O detalhe do sinal em **3:flow → Signals** mostra o prazo e a quantidade executada de todas as ordens vinculadas ao recibo. Se o horário de um fill informado pela BingX for posterior ou igual ao vencimento, Logs registra o aviso `monitor_chase_late_fill`. O Monitor contabiliza a quantidade executada na posição da estratégia.

## Motivos de entrada no paper

Os recibos registram se o sinal passou. O coletor relaciona o recibo da direção selecionada e a estratégia com o fill de abertura da carteira. Em registros antigos, uma aprovação pode estar sem fill e sem motivo de admissão publicado. Nesse caso, Logs mostra exatamente essa lacuna. Um recibo de avaliação normal que não gerou sinal não representa uma falha operacional.

Para o Monitor paper gravar também a decisão de admissão por carteira, o repositório inclui uma atualização compatível com o runtime que já possui o publicador de sinais. Ela preserva o recibo compartilhado entre estratégias e grava `paper_entry_reason` na observação da variante recusada. Os motivos incluem janela de entrada expirada, posição já aberta, funding pendente, marcação desatualizada e saldo ou quantidade insuficiente. [Patch do Monitor paper](../../execution/runtime/paper-entry-diagnostics.patch).

O Monitor também pode registrar `paperEntries` ao criar a decisão compartilhada. Isso permite identificar em **3:flow → Signals** uma barra avaliada com o paper desativado, mesmo que a configuração mude depois. [Patch do modo paper na decisão](../../execution/runtime/paper-mode-at-decision.patch).

Para verificar as duas atualizações em uma instalação que ainda precisa recebê-las, execute na raiz do syfra.

```sh
git -C ../zustmme apply --check "$PWD/execution/runtime/paper-entry-diagnostics.patch" \
  "$PWD/execution/runtime/paper-mode-at-decision.patch"
```

Na atualização programada do runtime, aplique o mesmo comando sem `--check`. Se a instalação já registra `paper_entry_reason`, verifique e aplique apenas o segundo patch. O processo do Monitor passa a gravar esses detalhes na próxima inicialização com a versão atualizada. As decisões históricas preservam os dados que o worker gravou na época.
