# Alertas de posições no Discord

[Documentação](../README.md#operação) · Operação

No terminal do operador, abra o sino à esquerda de **Settings**. Selecione Paper, Bybit ou BingX, cole a URL do webhook do Discord, marque abertura e/ou fechamento e clique em **Salvar**. Cada opção começa desligada. **Enviar teste** usa o webhook salvo e envia uma mensagem identificada como teste, sem dados financeiros. O teste só fica disponível com os serviços ligados e sem edições pendentes.

Cada destino tem sua própria configuração. Use um canal privado adequado para os dados de **todas** as carteiras Paper ou contas da corretora escolhida, incluindo ambientes de teste e futuros cadastros. É possível usar o mesmo webhook nos três destinos. A mensagem identifica simulação ou corretora e ambiente. Para distinguir contas na mesma corretora, inclui uma referência curta derivada do vínculo local. A configuração não habilita nenhuma corretora na instalação.

A URL não é devolvida pelo servidor. Deixar o campo vazio mantém o webhook salvo. Para trocar, cole o novo endereço e salve. Para apagar, use **Remover** e **Salvar**. Para pausar sem apagar, desligue as duas opções e salve. Uma troca de webhook descarta os envios pendentes daquele destino. Desativar um tipo de evento cancela sua fila. Uma mensagem já aceita no Discord permanece no canal.

## O que o alerta representa

- O servidor local do terminal consulta os registros a cada cinco segundos com os serviços ligados, inclusive com a aba fechada. A entrega depende desse servidor, dos registros de execução e do acesso HTTPS ao Discord. O gateway de convidados não permite configurar alertas.
- Só entram eventos novos após a ativação de cada opção. As mensagens podem chegar após a retomada em até 24 horas do evento. Abertura e fechamento completo entre consultas geram dois alertas quando ambos estão ativos. Ordem enviada, cancelamento sem execução, redução parcial e funding isolado não geram alerta.
- Abertura e fechamento mostram horário de execução, ativo, direção, estratégia, preço de entrada, quantidade, margem utilizada em USDT e alavancagem. A estratégia segue o identificador da entrada, com o nome formatado como no Flow. Entradas manuais aparecem como **Manual**. O fechamento acrescenta o preço médio de saída e o PnL líquido do trade inteiro, incluindo reduções. Dados ausentes aparecem como **Indisponível**.
- No Paper, o Monitor registra a alavancagem da posição nos preenchimentos de entrada e saída. A margem inicial corresponde à quantidade executada vezes o preço de entrada, dividida pela alavancagem. O PnL líquido soma o funding confirmado a `net_before_funding`. Enquanto houver funding pendente, o líquido fica indisponível.
- Na Bybit e na BingX entram execuções vinculadas ao Syfra, inclusive saídas externas reconciliadas. A margem vem da primeira observação da posição atribuível à entrada. O leitor guarda os dados por conta e entrada até o fechamento ou 24 horas sem atualização. A margem residual após uma redução e a margem total compartilhada entre estratégias ficam de fora. O símbolo **≈** indica uma estimativa com a quantidade executada, o preço médio de entrada e a alavancagem observada ou registrada na entrada. O PnL líquido vem de `linked_positions` quando taxas e funding são atribuíveis.
- Os alertas não incluem saldo da carteira nem PnL bruto. Novas tentativas de mensagens antigas também omitem esses dados e o horário do saldo. Elas mantêm os demais campos já gravados na fila.
- O armazenamento é local em `notifications/discord.sqlite3` sob a raiz de estado do Syfra. Mantenha-o privado. O Linux restringe o acesso ao usuário do serviço e o Windows usa ACL e DPAPI. A entrega não grava nos livros de execução. Redirecionamentos HTTP são recusados. Falhas de transporte, HTTP 429 e 5xx permitem até quatro novas tentativas. O histórico local evita duplicidade em consultas e reinícios normais. Se o Discord aceitar a mensagem e a confirmação se perder, uma nova tentativa pode duplicá-la.

## Validação e operação

Na referência `69e45454f043`, os alertas incluíam o saldo e o PnL bruto. Para reproduzir com relógio, contas, carteiras e transporte simulados, execute na raiz do Syfra

```sh
npm run validate -- plan --base HEAD
python3 -B -m unittest execution.tests.test_notifications execution.tests.test_position_view execution.tests.test_venues
npm test
npm run build
node tests/power.browser.mjs
npm run validate:matrix
```

O teste visual usa Playwright e Chromium. Se forem externos, defina `PLAYWRIGHT_MODULE` e `CHROME_PATH`. O registro comum seleciona `position-notifications` e `notifications-ui`. No cenário Paper, 2 unidades a 12,50 USDT com 10x resultam em 2,50 USDT de margem nos dois alertas, mesmo com uma redução parcial. O fechamento mostra 0,40 USDT líquidos. A simulação valida contratos e não mede retorno financeiro ou disponibilidade do Discord real.

Após integrar, confira a primeira abertura e o primeiro fechamento de cada destino com o livro da respectiva conta. Observe atraso, perdas, repetição, ambiente, valores e erros ao reabrir o sino. Repita após retomadas ou alteração de webhook. Se houver divergência, desative os alertas afetados e preserve os registros. Para reverter o código, retorne à versão anterior em manutenção compatível, preservando o estado, a gestão das posições, as ordens e as proteções. Não restaure carteiras de outro horário. A validação não autoriza execução financeira.
