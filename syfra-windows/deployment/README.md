# Operação do Syfra Windows 0.0.1

## Primeiro acesso por RDP

Use o atalho **Abrir Syfra** do perfil de operação autorizado. O acesso comum ao painel é separado da elevação necessária para configurar o serviço Codex e obter o token de execução.

### Acesso administrativo padrão

Conecte-se ao servidor como o administrador responsável pela instalação. Abra o atalho `C:\ProgramData\Syfra\Abrir Syfra.lnk` no Explorador e aceite a elevação. Também é possível executar o trecho abaixo em PowerShell elevado. Ele abre o navegador padrão e copia a senha gerada na instalação por até 60 segundos. Se preferir Chrome, abra o endereço nele. Evite redirecionamento e histórico da área de transferência ao manipular a senha.

```powershell
$r = Get-Content 'C:\ProgramData\Syfra\installation.json' -Raw | ConvertFrom-Json
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "C:\Program Files\Syfra\releases\$($r.backend)\deployment\windows\open.ps1"
```

Entre como **syfra** e cole a senha no diálogo do navegador. Use HTTP somente em **http://localhost:17831** ou **http://127.0.0.1:17831**. Cada origem mantém a sua autenticação. A senha fica protegida por DPAPI da máquina e ACL de Administrators/SYSTEM. O Terminal lê o hash. Não envie a senha por chat, logs ou argumentos de linha de comando.

A primeira instalação não importa contas ou estado do Linux. Em **Settings → Licença do AlgoMaker**, insira uma chave válida para este host e use **Ativar licença** se necessário. Em **Settings → Execution → Paper**, use **Create paper wallet**. Defina o ID e o capital simulado e clique em **Create and select wallet**. Confira a disponibilidade do controlador em Research. O executor BingX depende da opção de instalação descrita abaixo. Confirme a campanha e os limites no próprio painel. Confira a identificação nos dois workers, o último fechamento do Monitor e a carteira. Os testes usam diretórios temporários e não criam uma campanha no estado operacional.

Pode fechar o navegador ou encerrar o RDP. Os serviços permanecem no SCM. Para desligar, religar ou reiniciar o processamento, use os botões junto a Settings e leia o modal. Ao desligar, a gestão local para. Ordens e posições externas podem continuar abertas. O Terminal e o processo de supervisão ficam acessíveis e a intenção fica em `state\syfra-power.json`. Não edite esse arquivo manualmente.

## BingX no Windows

A opção `./deployment/deploy-lightsail.sh --bingx` inclui o executor no Supervisor da instalação. O deploy completo posterior conserva a opção. Paper permanece como destino inicial. A API local informa `bingx` separadamente de `mode`. A execução Bybit permanece indisponível. A Bybit continua como origem de sinais para o catálogo de contratos comuns.

1. Pelo RDP, abra **Settings → Execution → Live · BingX** e confira **Executor BingX ativo**. Se o painel já estava aberto antes da atualização, recarregue com Ctrl+F5.
2. Escolha **VST** para a conta de teste ou **Mainnet** para a conta real. Confira o ambiente exibido junto ao formulário. Informe um apelido e a API key e o secret apenas nesses campos. Não use chaves em chat, comandos ou registros de diagnóstico. Não coloque a mesma conta sob a gestão simultânea de outra instalação.
3. Use **Verificar e cadastrar em observação**. A consulta inicial é de leitura. A identificação da conta fica vinculada ao ambiente e a chave não é substituída por um segundo cadastro. Aguarde a primeira reconciliação. Confira identidade, saldo, posição, permissões e atualização do catálogo. Uma reconciliação incompleta não significa posição zero.
4. Para definir a alocação, execute pelo RDP `C:\ProgramData\Syfra\Token de execucao.lnk` como o administrador da instalação. O atalho copia o token local. Cole-o apenas no campo de autorização do Syfra e evite o redirecionamento da área de transferência no RDP. Após 60 segundos, limpa a área de transferência se o conteúdo ainda for o mesmo. O token não é a senha do Terminal nem a chave da BingX.
5. Selecione a conta e o ambiente em Settings, confira o destino em `/pesquisa` e revise a proposta. A Factory e o Monitor iniciam com a campanha aceita daquela conta e preservam os controles de CPU, licença e risco do Syfra. O cadastro não inicia campanhas. Revise e autorize a negociação separadamente no painel de execução. O status de executor ativo indica que o processo está respondendo. Verifique o estado de admissão da conta, as proteções e a reconciliação antes de operar.

**Se a cobertura estiver indisponível**, consulte o último erro em **Contract coverage**. O executor pode responder normalmente mesmo com o catálogo de pares indisponível. A atualização cruza a fonte de sinais Bybit com os contratos da BingX do ambiente escolhido. Uma recusa regional da Bybit impede a atualização mesmo quando a BingX responde. Mantenha a conta em observação. Confirme que a origem está acessível e que o catálogo atual mostra os pares elegíveis antes de liberar entradas. Consulte o [diagnóstico da publicação](../HOMOLOGACAO.md).

O Terminal envia pedidos ao executor por arquivos temporários cifrados com DPAPI em `exchange`, protegido pelas permissões de serviço. Cada pedido tem identificação única, instância de destino e prazo para ser recolhido. Não há nova porta TCP. O cofre persistente `broker` limita acesso a SYSTEM, administradores e SyfraSupervisor. O cadastro em `state\live\accounts.json` contém referências e identidade verificada. O arquivo de autorização em `operator` fica restrito ao administrador e ao sistema.

O botão geral interrompe também a gestão local do executor e dos workers de todas as contas. Ordens e posições podem permanecer abertas na corretora. Para reversão antes do primeiro cadastro, use `--rollback` com o sistema ocioso e confira `--smoke`. A presença de cadastro ou histórico operacional bloqueia a troca completa automática. Nesse caso, preserve o executor, as proteções e o histórico e reconcilie a responsabilidade de execução antes da manutenção. Nunca apague o ledger ou o cadastro para passar pela verificação.

### Entrada da BingX pendente de conciliação

Se o Monitor publica sinais e o executor suspendeu novas entradas, selecione a conta afetada e confira **Executions → Orders** e **Fills**. Uma recusa explícita da assinatura sem indício de execução encerra a tentativa. Se a resposta do envio for incerta, a reserva é mantida para evitar duplicar a exposição.

Para uma entrada a mercado do Monitor sem ID da corretora ou execução, a verificação automática adicional começa 90 segundos depois de vencer o sinal. Também é possível solicitar a mesma conferência em **Settings → Execution** ou **Executions → Reconciliar entrada**. Confira a conta, o contrato e o horário, informe o token de autorização local e escolha **Consultar BingX e reconciliar**.

O executor só libera a reserva local após duas conferências da mesma conta sem posições, ordens abertas ou registro da tentativa por ID, histórico de ordens e execuções. Ele também verifica se a reserva permaneceu intacta. Uma posição, execução parcial, proteção identificada, divergência ou leitura incompleta impede a liberação. Confira o histórico na corretora se a pendência continuar. A conferência adicional exige histórico dentro dos últimos sete dias e não se aplica a saídas, ordens manuais ou ordens com limite.

A liberação preserva o histórico, não cancela ordens e não reenvia o sinal vencido. Se o Live continuar autorizado, novos sinais podem ser avaliados após a próxima conciliação. O Live desarmado permanece desarmado. Não use **Reset Factory** para tratar uma pendência de execução.

O administrador da instalação pode obter o token pelo atalho local descrito em [BingX no Windows](#bingx-no-windows). A conferência automática dispensa o token.

### Funding pendente e alvos cadastrados na BingX

Quando a BingX responde com o código `100410` à consulta de funding em `/openApi/swap/v2/user/income`, o Syfra mostra **Funding pendente** para os contratos afetados. Se as posições, ordens e execuções foram confirmadas, a gestão segue com esses dados. O executor volta a consultar o intervalo pendente automaticamente, inclusive após reiniciar. Os resultados líquidos que dependem do histórico incompleto ficam indisponíveis até a conciliação.

Confira **Executions → Orders → Detalhes** para ver o gatilho e a referência de preço de um stop ou take profit cadastrado na corretora. **Posição inteira** indica que a BingX marcou a ordem para fechar a posição integral. O Syfra mostra a última leitura e preserva a ordem externa. O gatilho pode diferir do preço final de execução.

Se a conta também indicar **STALE**, confira o horário da última leitura, o motivo e a posição com suas proteções diretamente na BingX. Uma falha de leitura de posições, ordens ou execuções exige conciliação própria. Evite redefinir o Factory ou duplicar uma ordem para tentar atualizar o histórico.

## Pesquisa por agente e licença

A licença é local à instalação Windows. Em Settings confira o estado e faça a ativação com uma chave autorizada, diretamente no servidor. O runtime usa o perfil de serviço em `C:\ProgramData\Syfra\profile`. Uma ativação avulsa no perfil do administrador pode não aparecer no Terminal. Verifique o estado novamente no painel após recarregar. Sem licença o controlador recusa o início de campanhas.

Para usar o ChatGPT no Codex do Syfra, abra pelo RDP a pasta `C:\ProgramData\Syfra` e execute **Conectar Codex**. Aceite a elevação, conclua o login no navegador do servidor e aguarde a mensagem de confirmação. Se o navegador não retornar ao CLI, encerre essa tentativa e use **Conectar Codex por codigo**. Siga as instruções do CLI na sua tela. Nunca envie o código pelo chat. Reabra Settings e confirme a presença do CLI e da credencial. Repita o procedimento se a sessão for revogada.

O atalho abre um perfil temporário exclusivo em `operator`. Depois do login, o script cifra a sessão com DPAPI da máquina, restringe o acesso em `codex-sessions` a SYSTEM, administradores e SyfraSupervisor e troca o marcador de configuração. O supervisor recupera e cifra novamente tokens renovados em cada pesquisa. Não copie o perfil pessoal do administrador. Após uma interrupção forçada durante o login, verifique se ficou uma pasta temporária `operator\login-<id>` e remova somente a pasta da tentativa encerrada.

### Reparo do CLI do Codex

A instalação Windows x64 do Syfra usa `codex.exe` e `codex-code-mode-host.exe` juntos em `C:\Program Files\Syfra\tools`. A existência do primeiro arquivo e a resposta de `--version` sozinhas não comprovam que o modo de código funciona. O instalador atualizado confere os dois hashes e assinaturas antes de publicar arquivos ausentes. Se um arquivo existente for divergente, a operação para sem substituí-lo.

Para uma instalação manual ou para complementar uma instalação anterior, use o diretório `package\vendor\x86_64-pc-windows-msvc\bin` do [pacote oficial 0.178.0](https://registry.npmjs.org/@openai/codex/-/codex-0.178.0-win32-x64.tgz). O SHA-256 do arquivo TGZ é `f46df8a75169eb560dc97aad9d1d70dd25a485a92327d876e22920607ea4f440`. Use os dois executáveis do mesmo pacote. No PowerShell elevado, na raiz da cópia atual do repositório, ajuste o caminho local do pacote extraído.

```powershell
$bin = 'C:\SyfraStage\package\vendor\x86_64-pc-windows-msvc\bin'
powershell.exe -NoProfile -NonInteractive -File .\deployment\windows\install-codex.ps1 -Source "$bin\codex.exe"
```

As novas pesquisas abrem um processo novo. Não é preciso parar o supervisor, alterar o login ou reinstalar o backend. Para reverter somente a adição do auxiliar, aguarde o fim das pesquisas e retire exclusivamente a nova cópia verificada de `codex-code-mode-host.exe` para uma pasta administrativa protegida. Isso volta a impedir o uso do modo de código. Preserve o CLI anterior, as sessões, contas e históricos. Ao atualizar a versão do CLI, revise os hashes do pacote, dos dois executáveis e do login e teste novamente o transporte MCP.

### Configuração com chave de API

Para a opção por chave de API, instale o executável aprovado em `C:\Program Files\Syfra\tools` e execute o comando abaixo no PowerShell elevado. Use `claude` em vez de `codex` para o segundo provedor. O prompt protegido pede a chave. A operação troca o método de autenticação do provedor.

```powershell
$r = Get-Content 'C:\ProgramData\Syfra\installation.json' -Raw | ConvertFrom-Json
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "C:\Program Files\Syfra\releases\$($r.backend)\deployment\windows\configure-agent.ps1" -Provider codex
```

O segredo fica em `agents` com DPAPI e leitura pelo SyfraSupervisor. O Terminal recebe um marcador de configuração. A existência do executável e do marcador não comprova autenticação. A sessão de pesquisa usa diretório temporário e ferramentas MCP restritas. Confira a configuração, o modelo e o recibo da pesquisa no painel antes de aceitar qualquer hipótese. A chamada externa ao provedor requer autorização do operador para o conteúdo da tese. Não há importação de sessão Linux ou de chaves de corretoras. Use o formulário da conta para as credenciais de corretora.

## Destinos do Windows

O checkout não define servidor nem chave. A partir de `syfra-windows`, crie o arquivo local uma vez. O exemplo usa endereços reservados para documentação. O comando preserva uma configuração existente.

```bash
mkdir -p .state
if [ ! -e .state/targets.json ]; then
    install -m 600 deployment/targets.example.json .state/targets.json
fi
```

Substitua os exemplos no arquivo local. Cada entrada de `targets` define `host`, `user`, `key` (caminho da chave privada no Linux) e `mode`. Guarde apenas o caminho da chave. Nunca inclua senha ou chave privada no JSON. A publicação recusa arquivos graváveis pelo grupo ou por outros usuários. O build e a verificação do ZIP dispensam esse arquivo.

- Selecione um perfil com `SYFRA_WINDOWS_TARGET`. A chave opcional `default` na raiz do JSON permite escolher um padrão apenas na máquina de operação.
- Para um servidor dedicado use `standalone`. Para um servidor compartilhado use `shared` e liste em `pools` os nomes dos pools IIS obrigatórios. São aceitos letras ASCII, números, ponto, hífen e sublinhado. A publicação verifica os pools antes e depois da troca.
- Para SSH administrativo, `SYFRA_SSH_USER` e `SYFRA_SSH_KEY` permitem selecionar a identidade de envio. Confirme o destino com o operador antes de executar qualquer comando remoto.

No primeiro envio por conta comum, configure `clientFingerprint` com a impressão de `ssh-keygen -lf CAMINHO_DA_CHAVE.pub` e `hostFingerprint` com a impressão confirmada pelo RDP. Use o formato `SHA256:…`. Após verificar o servidor e registrar a chave ED25519 em `known_hosts`, execute `SYFRA_WINDOWS_TARGET=dedicado ./scripts/enviar-windows.sh`. O script aceita somente o usuário indicado pelo perfil dedicado, confere as duas impressões e registra a chave pública no perfil desse usuário. Se o OpenSSH pedir senha, digite-a apenas no terminal. O script envia o ZIP sem instalar serviços.

No servidor dedicado, a verificação não exige a instalação do IIS. Se o serviço existir, o deploy identifica os pools iniciados e verifica que permanecem ativos. A leitura dos arquivos internos de estado requer uma sessão autorizada no Windows. A criação ou atualização de serviços no Windows exige sessão elevada. O preflight recusa uma sessão sem esse privilégio antes do envio do ZIP. Uma conta comum pode ser usada para a transferência manual dos arquivos e um administrador pode verificar os hashes e executar a instalação em diretório protegido no RDP. Não conceda acesso administrativo permanente para transferir arquivos.

1. Pelo RDP verifique a conta e o serviço OpenSSH, o perfil de rede e a escuta em TCP 22. Limite a origem do SSH no firewall externo e no Windows aos IPs administrativos necessários. Mantenha o painel na interface local de loopback.
2. Confira a impressão SHA-256 da chave pública ED25519 do host via `ssh-keygen.exe -lf "$env:ProgramData\ssh\ssh_host_ed25519_key.pub"` em uma sessão de confiança. Compare antes de registrar em `known_hosts`.
3. Confira CPython 3.11 x64 em `C:\Program Files\Python311\python.exe`, o .NET Framework 4.8 ou superior e as dependências abaixo. Verifique as consultas públicas da Bybit Linear e da BingX Mainnet e VST a partir do próprio servidor. Um resultado de rede não comprova elegibilidade da conta ou permissão de negociação.
4. Para a primeira publicação com executor, use `--bingx`. Confira a identidade da release, a assinatura do CLI, o estado de serviços e o catálogo de cada ambiente. Refaça o login no Codex e confira a licença pelo RDP. A instalação não transfere sessões, contas, dados da campanha ou permissões da origem. Não opere a mesma conta em dois executores.

### Envio sem elevar o usuário SSH

No Linux, execute `SYFRA_WINDOWS_TARGET=dedicado ./deployment/deploy-lightsail.sh --stage-bingx`. O comando valida o pacote, confere a pasta da conta SSH, envia apenas o ZIP e compara o SHA-256 remoto. Isso não instala serviços. Use o identificador e o hash do Linux, verificados por canal independente. A pasta do usuário é gravável e não deve ser usada para executar scripts elevados.

No PowerShell de administrador pelo RDP, confira o caminho do perfil informado pelo envio e substitua `PERFIL_DE_ENVIO`, `RELEASE_ID` e `ZIP_SHA256`. O bloco copia o ZIP para um diretório novo em Program Files e só extrai o instalador depois de verificar a cópia protegida.

```powershell
$ErrorActionPreference = 'Stop'
$id = 'RELEASE_ID'
$hash = 'ZIP_SHA256'
$src = "C:\Users\PERFIL_DE_ENVIO\Syfra-$id.zip"
$dir = Join-Path $env:ProgramFiles ("SyfraStage-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $dir | Out-Null
$zip = "$dir\$id.zip"
Copy-Item -LiteralPath $src -Destination $zip
if ((Get-FileHash $zip).Hash -ne $hash) { throw 'ZIP divergente' }
Add-Type -AssemblyName System.IO.Compression.FileSystem
$pkg = [IO.Compression.ZipFile]::OpenRead($zip)
try {
  $entry = $pkg.GetEntry('deployment/windows/install-staged.ps1')
  [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, "$dir\install.ps1")
} finally { $pkg.Dispose() }
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$dir\install.ps1" -ReleaseId $id -Hash $hash
if ($LASTEXITCODE) { throw 'Confira o erro acima' }
```

O instalador usa o Python 3.11 x64 instalado no caminho do produto. Se ausente, baixa o instalador 3.11.9 da Python Software Foundation, confere o SHA-256 e a assinatura e instala para a máquina sem alterar o PATH ou solicitar reinício. O Codex Windows 0.178.0 usa o pacote do registro npm verificado por hash, com conferência do executável e da assinatura. A primeira execução também requer acesso às origens do runtime descritas abaixo. O programa é instalado com serviços próprios e o executor BingX habilitado. Revise o status final e a cobertura. O login no Codex e a licença do motor são locais à nova instalação.

Se a validação do ZIP falhar, não execute arquivos da pasta do usuário. Repita o envio do artefato verificado. Se houver falha após iniciar o instalador, confira o par de versões e o estado antes de repetir. A primeira instalação não tem versão anterior para rollback. Cada destino mantém suas próprias contas, serviços e autorizações. Em máquina com histórico, respeite a seção de recuperação.

## Atualização com SSH administrativo

O checkout Linux precisa de Python 3.11+, Git, Node compatível com o Syfra e dependências do npm já instaladas de acordo com o lock. Para preparar uma máquina nova, use `npm ci` no Syfra. Mantenha os projetos irmãos syfra e zustmme e o QuantInsight em ../../quantum/quantinsight. O build lê os arquivos públicos dos worktrees e não aplica stash, reset ou checkout. O indicador dirty cobre o repositório inteiro. O hash cobre só os insumos declarados. Inspecione os novos arquivos de código antes de incluir dados no produto.

```bash
cd ~/Projects/SPECTRALNULL/syfra-windows
export SYFRA_WINDOWS_TARGET=dedicado
./deployment/build-windows.sh
./deployment/deploy-lightsail.sh --preflight
./deployment/deploy-lightsail.sh
./deployment/deploy-lightsail.sh --status
./deployment/deploy-lightsail.sh --smoke
```

O build usa o ZIP oficial Node x64 validado pelo SHA-256. Na primeira execução, para usar um arquivo já baixado, defina SYFRA_NODE_ARCHIVE. O cache posterior fica em artifacts/cache. O ZIP, o manifesto, a evidência e SHA256SUMS ficam em artifacts/syfra-windows/0.0.1. O upload exige o último conjunto coerente. Cada build cria um ID novo. Os arquivos auxiliares da pasta principal apontam para o último build. O subdiretório reports guarda a evidência por ID. Se qualquer identidade divergir, revise o diff e refaça o build. Para conferir o ZIP sem transferir, use `python3 -B deployment/release.py verify` e, no Syfra, `python3 -B -m validation run --archive CAMINHO_DO_ZIP --fresh`.

O servidor precisa de CPython 3.11 x64 instalado para a máquina, .NET Framework 4.8, Windows PowerShell 5.1 e NTFS. O pacote inclui Node, os fontes de QuantInsight, as versões e hashes das dependências, o instalador e as provas. O runtime Python usa a base do servidor. O instalador obtém os wheels do PyPI e o motor do fornecedor na criação do venv. O wheel comercial e a licença não são redistribuídos no ZIP. Guarde acesso a essas origens para um cache novo. O build do QuantInsight usa o backend de build do pyproject. Não há instalação global com pip.

O SSH exige a identidade já conhecida do servidor e a chave local selecionada. A instalação usa as pastas do Syfra em Program Files, ProgramData e Deploy. Os pools IIS permanecem sob o controle do administrador do servidor.

### Manutenção com o Factory concluído e o Monitor em pausa

A atualização completa com `-TransferObservedFrom` aceita uma seleção concluída quando o controlador confirma **Pausar Monitor** para a mesma campanha e a admissão está bloqueada. Se o operador também parou o Factory, o instalador confere a revisão da pausa do Factory em `control.sqlite3`, o perfil da pesquisa e o recibo posterior de pausa do Monitor. Uma pausa sem esses recibos, uma campanha em execução ou uma ordem em aberto impede a troca. Não edite o banco nem reinicie o Factory para contornar essa verificação.

Antes de iniciar, siga o procedimento de [transferência em observação](../AGENTS.md#transferência-em-observação). Conserve as pausas feitas pelo operador, inclusive após a instalação. Confira a seleção, a revisão e os métodos do Monitor. Deixe a criação de uma nova pesquisa e a autorização de Live para o operador.

Se um sinal não gerou uma ordem, compare o horário de publicação e a validade em **Signals** com a decisão dessa conta em **Executions**. Um recibo expirado antes do envio não representa rejeição pela corretora. Confira os erros de conciliação do mesmo intervalo e preserve a decisão original, sem reenviar o sinal.

## Saúde e recuperação

* `--frontend` exige novo build e backend com o mesmo hash. Troca o apontamento dos assets sem parar workers. Recarregue o navegador depois. `--full` é o padrão.
* `--status` apresenta versões, IDs, serviços, heartbeat, PIDs, uso de disco e saúde HTTP. No servidor, consulte `Get-Service SyfraWindowsTerminal,SyfraSupervisor`, `Invoke-RestMethod http://127.0.0.1:17831/healthz` e, com o navegador autenticado, `/api/windows`. Observe `C:\ProgramData\Syfra\logs\supervisor.jsonl` e o log System do SCM. Cada processo Python de consulta tem vida curta.
* A cada atualização confira o estado dos pools, os PIDs e o avanço dos heartbeats. Durante campanha, compare latência e uso do disco com o início de cada turno. Atraso persistente, erros de acesso SQLite, reinícios sucessivos ou divergência de versão pedem investigação antes de novas admissões. Não apague checkpoints, WAL, ordens ou carteiras. Ajuste config\limits.txt somente em manutenção. As quatro linhas são núcleos do Factory, GiB do Supervisor, processos por Job e piso livre em GiB. Padrões 1, 4, 32 e 12. O Job do Terminal tem 2 GiB. O piso impede novos lançamentos do Factory. Verifique a expansão de SQLite separadamente.
* `--rollback` volta ao par anterior de backend e interface se for compatível. O primeiro deploy não tem anterior. Mudanças completas exigem estado íntegro e ocioso, sem carteira exposta, pedido pendente ou campanha em curso. Uma campanha Paper pausada exige compatibilidade de versões, código dos workers, política preservada durante a troca e confirmação de que a Factory não tem pesquisa em processamento. Os locks devem estar livres após a parada. Se houver bloqueio, preserve o worker atual e reconcilie antes de nova tentativa. A instalação guarda apenas os apontamentos anteriores em backups. Não restaura o ledger de outra data. Um erro de transferência antes da troca permite nova execução. Não exclua releases referenciadas em installation.json ou no SCM.
* Confira [as limitações de homologação](../HOMOLOGACAO.md) antes de qualquer operação. Uma prova técnica não concede permissão para negociar.

## Roteiro de regressão

1. Confira o pacote com `sha256sum -c SHA256SUMS` na pasta do ZIP. O histórico de novas compilações fica também em `reports/<releaseId>`. Compare as quatro identidades de fonte de `manifest.json` e o veredito técnico de `validation-report.json`. O relatório do build deixa a instalação nativa pendente até a prova no servidor.
2. Use `--preflight`, `--status` e `--smoke` antes e depois de uma manutenção. O último comando consulta HTML, JS e APIs autenticadas sem exibir a senha. Compare os IDs de backend e frontend, heartbeat, geração e PIDs. Confirme os pools de IIS. Confira também o relatório do motor em `C:\Program Files\Syfra\runtime\<chave>\proof\<releaseId>.json` para o backend.
3. Para um teste visual, mude exclusivamente os assets, faça o build e use `--frontend`. O Terminal e o Supervisor devem conservar seus PIDs. Confira o atributo content da meta syfra-release no HTML e o ID em `/api/windows`. Use `--rollback` para recuperar o par anterior. Uma segunda reversão alterna os dois pares. Se a aplicação mudar de backend, a interface pode ficar indisponível durante a troca. Não faça o teste sobre uma campanha operacional.
4. Para verificar a continuidade com dados reais de mercado, aguarde licença válida e use uma carteira de simulação identificável. Registre campanha, ID da carteira, saldo, hora UTC do último evento, revisão e PIDs. Feche o navegador, desconecte o RDP e confira por SSH após um ciclo do Monitor. Faça logoff e repita. Confira avanço dos fechamentos, ausência de duplicação e eventuais lacunas. Não confunda ausência de sinal com ausência de heartbeat.
5. Se o painel não responder, confira o SCM com os comandos abaixo. Se apenas o Terminal estiver parado, religue só esse serviço. Para o Supervisor, reconcilie a intenção e a carteira antes de religar. O Supervisor lê a intenção gravada. Um desligamento pelo painel permanece vigente mesmo com o SCM em Running. Nunca inicie outro launcher para a mesma pasta.

```powershell
Get-Service SyfraSupervisor,SyfraWindowsTerminal
Get-CimInstance Win32_Service -Filter "Name='SyfraSupervisor' OR Name='SyfraWindowsTerminal'" |
  Select-Object Name,StartName,State,StartMode,ProcessId
Invoke-RestMethod http://127.0.0.1:17831/healthz
Get-Content 'C:\ProgramData\Syfra\logs\supervisor.jsonl' -Tail 20
```

Para recuperar um serviço comprovadamente parado use `Start-Service SyfraWindowsTerminal` ou `Start-Service SyfraSupervisor` em PowerShell elevado. Se a transferência falhar, volte a executar o deploy do mesmo ZIP. Se o bloqueio for uma incompatibilidade de esquema, mantenha a versão atualmente instalada, preserve o estado e prepare a migração em cópia isolada. A reversão do código local exige manter o validador e o empacotador na mesma revisão. Não reverta arquivos privados ou configurações do operador.

O antigo `syfra.exe`, os comandos no topo da árvore e os scripts em `tools/` para a prévia usam os contratos fixados em `preview.json` e seus patches. Misturar esses utilitários de Flow com o runtime 0.0.1 gera respostas 503 por diferenças na assinatura de leitura. Use exclusivamente os comandos de `deployment/` nesta instalação.
