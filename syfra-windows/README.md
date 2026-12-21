# Syfra Windows 0.0.1

Distribuição nativa x64 para Windows Server. O terminal web usa o build React atual do Syfra e os mesmos módulos de pesquisa, Factory, Monitor, Paper e execução BingX. O Windows controla processos e armazenamento. Veja o [guia de operação e atualização](deployment/README.md) e a [matriz de homologação](HOMOLOGACAO.md).

O [Syfra](https://github.com/spectralnull/syfra-release/tree/main/syfra) foi criado para Linux. Há também uma [versão para macOS](https://github.com/spectralnull/syfra-release/tree/main/syfra-mac).

## Gerar o pacote

No Linux, mantenha `syfra`, `syfra-windows`, `zustmme` e `quantinsight-lite` em pastas irmãs. O build usa Python 3.11 ou superior e Node.js 22.12 ou superior. Instale as dependências do Syfra e execute os comandos abaixo a partir de `syfra-windows`.

```bash
(cd ../syfra && npm ci)
./deployment/build-windows.sh
python3 -B deployment/release.py verify
```

O verificador informa o caminho do ZIP, a versão e os hashes. O build é local. Confira os [requisitos de instalação](deployment/README.md) e o [destino de publicação](deployment/README.md#destinos-do-windows) antes de transferir. Os destinos ficam no arquivo local `.state/targets.json`. Nenhum endereço de servidor acompanha o checkout.

## Abrir o terminal

No Windows, use o navegador local em http://localhost:17831 ou http://127.0.0.1:17831. O primeiro acesso pede autenticação. A licença AlgoMaker é separada. Não use o antigo syfra.exe para iniciar esta instalação. Ele contém a prévia portátil, com outro estado e outra versão.

## Licença

O código original do Syfra para Windows está sob a [licença MIT](LICENSE). Copyright (c) 2026 SPECTRALNULL.

O código próprio do zustmme e o código autorizado do QuantInsight Lite usam MIT. O arquivo `engine.py` de Market Structure Shift no Lite conserva a MPL-2.0. As demais dependências, os dados e o motor AlgoMaker mantêm seus próprios termos. O ZIP inclui os [avisos de terceiros](https://github.com/spectralnull/syfra-release/blob/main/syfra/THIRD_PARTY_NOTICES.md) e as licenças do Node.js e da fonte Fira Code.

---

## Arquivo histórico da prévia 0.1.0-preview.6

O binário histórico `syfra.exe` fica apenas na máquina de operação. Ele antecede a incorporação das licenças ao pacote e contém uma cópia anterior do zustmme. Para redistribuição use o ZIP atual com os avisos de cada componente. As instruções abaixo aplicam-se exclusivamente à prévia, cujo descritor foi movido para `preview.json`. Para a versão 0.0.1, siga o guia acima.


Aplicativo x64 para Windows Server com interface gráfica. Abra **syfra.exe**, identificado pelo ícone Silver Serpent. O executável portátil contém o terminal compilado e o Node.js x64. Na primeira abertura, extrai a distribuição em `%LOCALAPPDATA%\Syfra\portable`. Você pode copiar apenas esse executável para o servidor e usá-lo com uma conta Windows comum. O launcher permite abrir o terminal, configurar o operador, escrever uma tese em **/pesquisa · Campanha Paper** e acompanhar o Monitor.

## Primeira pesquisa pelo desktop

1. Use Windows com Desktop Experience, .NET Framework 4.7.2 ou posterior. O terminal usa a cópia de Node incluída na distribuição. Em **Configurações → Runtime**, use **Preparar ambiente Paper** com CPython 3.11 x64, Git e seu checkout autorizado do QuantInsight. O assistente prepara um venv separado no perfil Windows e verifica o download do motor. Você também pode selecionar um venv já instalado. Salve as configurações. Para atualizar a instalação da prévia .4 para a pesquisa 2h, prepare um venv em pasta nova, selecione-o e valide o motor. Para escrever uma minuta basta selecionar o venv e configurar o agente de pesquisa.
2. Na aba **Pesquisa** escolha Codex ou Claude, com o respectivo CLI instalado no PATH. Configure a chave do provedor ou o login local desse CLI. Selecione o MCP oficial, um endereço HTTP(S) próprio com suas ferramentas, ou desative o MCP adicional. O token de um servidor próprio e as chaves das contas são configurados em campos separados. As preferências e credenciais do desktop ficam protegidas com DPAPI em `%LOCALAPPDATA%\Syfra\desktop` para o usuário Windows.
3. Em **/pesquisa · Campanha Paper**, escreva a tese e escolha **Interpretar tese**. O agente conversa com a ferramenta local do Syfra e devolve o perfil para revisão. Quando faltar uma definição, o texto continua no editor para você complementar. Antes da instalação do motor compatível, o agente pode preparar a minuta com o manifesto do worker. A compilação das estratégias e a consulta às capacidades do motor instalado exigem o venv com AlgoMaker e QuantInsight.
4. Para iniciar a mineração, ative a licença em Configurações, selecione o wheel compatível, execute **Validar motor** com o SHA-256 do fornecedor e confirme **Iniciar Paper**. O capital informado é usado na criação da carteira. **Abrir 3:flow** acompanha a campanha. Mantenha aberta a janela de supervisão durante sua execução. [Configuração da campanha Paper](engine/desktop-campaign.md)
5. Para cadastrar uma conta Bybit ou BingX, selecione a corretora e o ambiente em Configurações e use a verificação autenticada. A qualificação de envio e conciliação de ordens reais no Windows ainda está pendente.

O serviço do terminal é opcional para a interface portátil. A instalação abaixo acrescenta o atalho de desktop e integra o comando `/pesquisa` do terminal ao editor nativo. O serviço de observação pode permanecer ativo ao encerrar a sessão. A supervisão da campanha Paper pertence à sessão do operador.

## Acompanhar a campanha em 3:flow

Em **Configurações**, escolha a carteira Paper ou a conta Bybit/BingX do operador, o Python do runtime e a pasta de estado. Clique em **Abrir 3:flow** no launcher. A janela abre no navegador e acompanha o destino selecionado.

- **Positions** mostra posições abertas e encerradas. **Wallet** acompanha o patrimônio e o P&L disponível no mesmo extrato.
- **Executions** reúne fills, ordens, funding e atividade. **Signals** mostra os sinais e as avaliações da campanha, com filtros e detalhes.
- Em **Actions**, consulte o estado, pause ou retome o Monitor e altere os métodos admitidos para as próximas operações.
- Para acompanhar outro destino, mude a seleção em Configurações e abra uma nova sessão de Flow. Uma conta live precisa de um executor que já publique dados na pasta configurada. O Flow identifica extratos desatualizados ou indisponíveis.

Mantenha o console PowerShell da sessão aberto enquanto usa o Flow. **Terminal · observação** continua disponível para navegar na interface de demonstração. O serviço Windows de observação é compartilhado e só a sessão aberta pelo operador tem acesso aos dados da sua carteira ou conta.

## Instalar o serviço opcional

1. Na máquina de origem, copie o arquivo `artifacts/syfra-windows-0.1.0-preview.6.zip` para o servidor. Compare o resultado do comando abaixo com o SHA-256 publicado na origem em `artifacts/syfra-windows-0.1.0-preview.6.zip.sha256`.

   ```powershell
   Get-FileHash .\syfra-windows-0.1.0-preview.6.zip -Algorithm SHA256
   ```

2. Após conferir o hash, extraia o ZIP em uma pasta própria. Execute estes comandos em **Windows PowerShell 5.1 x64**, com elevação para a instalação. O alvo mínimo do guia é Windows Server 2019 com .NET Framework e o compilador x64 do sistema.

   ```powershell
   Expand-Archive .\syfra-windows-0.1.0-preview.6.zip -DestinationPath .\syfra-preview
   Set-Location .\syfra-preview
   .\Test-SyfraPrerequisites.ps1
   .\Install-Syfra.ps1 -FactoryWorkers 4 -ExecutionVenue BingX
   .\Get-SyfraStatus.ps1
   .\Open-Syfra.ps1
   ```

   Se o Windows marcou o ZIP como arquivo baixado e a política local bloqueia os scripts, aplique `Unblock-File` ao ZIP conferido **antes** de extraí-lo em uma pasta nova, conforme a política do servidor.

O endereço padrão é `http://127.0.0.1:17831/`. O launcher abre o Chrome quando instalado em Program Files e usa o navegador associado ao sistema como alternativa. Se a porta já pertencer a outro aplicativo, escolha outra com `Install-Syfra.ps1 -Port 17832`. O instalador registra o serviço `SyfraWindowsTerminal` no SCM, em `LocalService`, com inicialização automática e recuperação. A configuração do serviço independe da sessão RDP. Os binários versionados ficam em `%ProgramFiles%\Syfra\releases` e o registro de instalação em `%ProgramData%\Syfra\installation.json`.

## O que está disponível

| Componente | Disponibilidade na prévia |
| --- | --- |
| Terminal | Navegação do Syfra e ferramentas de mercado com o dataset de demonstração. O indicador de observação fica visível. |
| Estado | `Get-SyfraStatus.ps1 -AsJson` consulta serviço e listener. Identifica campanha, workers configurados/ativos, último candle, executor e conciliação. Campos operacionais ficam vazios enquanto seus componentes estão indisponíveis. |
| Motor | Prova isolada do wheel do AlgoMaker, do MCP e de um backtest com histórico local. A prova gera um relatório com a etapa e o motivo de uma eventual falha. |
| Flow do operador | Positions, Wallet, Executions e Signals para o destino selecionado, com leitura do estado local. |
| Monitor | Pausar, alterar entrada e saída, salvar e retomar uma campanha local já preparada. A sessão verifica a identidade da carteira ou conta, a revisão da campanha e a presença dos workers. |
| Paper | A aba **Activity** de **Executions** reúne as ocorrências da carteira. Os sinais da estratégia continuam na janela **Signals**. |
| Desktop e pesquisa | Launcher WinForms com ícone, perfil por usuário, agente Codex ou Claude, MCP por URL e interpretação por texto com revisão da proposta Paper. |
| Factory e Monitor Paper | Início e retomada nativos após a prova local do motor. Reutilizam o controlador, as carteiras e o diário de campanhas. |
| Contas live | Configuração e leitura autenticada por conta e ambiente. A execução de ordens em mainnet no Windows aguarda homologação. |

### Controlar o Monitor de uma campanha local

No PowerShell do operador, a partir da pasta extraída, indique o Python do venv do motor e a raiz de estado que contém o registro de contas. Este exemplo supõe uma instalação operacional em `C:\SyfraRuntime`. Substitua os caminhos pelos da sua máquina.

```powershell
.\Open-Syfra.ps1 -MonitorScope 'bingx/mainnet/bingx-mainnet' -StateDirectory 'C:\SyfraRuntime\state' -PythonPath 'C:\SyfraRuntime\venv\Scripts\python.exe'
```

Para uma conta Bybit, use `bybit/mainnet/<id-da-conta>`; para a carteira Paper selecionada, use `paper`. Cada janela tem seu próprio destino. O launcher abre o navegador com uma sessão local de uso único. Mantenha essa janela do PowerShell aberta enquanto opera. Com o destino Paper, **Executions → Activity** mostra os eventos da carteira local selecionada. Para consultar a revisão e a capacidade por script, use os mesmos parâmetros com `Get-SyfraStatus.ps1 -AsJson`.

Em **Actions**, escolha **Pausar Monitor**, **Alterar entrada e saída**, **Salvar métodos** e **Retomar Monitor**. A configuração vale para novas posições admitidas após a retomada. Ordens e posições já admitidas continuam sob a política original, incluindo o stop de proteção. A pausa preserva a campanha e a atividade do Factory.

Escolha entrada e saída independentemente entre mercado, limite GTC, IOC, Chase único e Chase contínuo. No Chase único, configure a espera até o cancelamento do saldo da ordem; no contínuo, configure também o máximo de reajustes. A entrada respeita o prazo do sinal. Na Bybit, campanhas que exigem stop anexado e limite de slippage requerem uma entrada limite. A sessão live também confere a capacidade e o vínculo do executor local com a campanha.

Um estado vazio, heartbeat vencido ou executor de outra conta mantém os comandos indisponíveis. O instalador inicia em observação e não cria uma campanha. Para executar o Monitor de uma pesquisa já concluída em um runtime Windows preparado, siga o [roteiro do motor](engine/README.md).

### Homologação do motor

O baseline da estratégia é o AlgoMaker **0.0.219**. Para uma instalação Windows nova, o candidato publicado é o wheel oficial **0.0.223** para CPython 3.11 x64. Em 3 de dezembro de 2026, o índice do fornecedor listava wheels Windows de 0.0.220 a 0.0.223. A versão 0.0.223 exige a prova de paridade e de campanha descrita no roteiro. Instale o wheel e a QuantInsight no venv indicado em Configurações. [Índice do motor](https://algomakers-mcp.vercel.app/claude/simple/mm-engine/)

A prova usa um venv CPython 3.11 x64 com o motor instalado e a revisão do QuantInsight indicada no roteiro abaixo. Além do hash, verifica os módulos nativos instalados, o MCP por stdio e o replay de 96 candles públicos de XRPUSDT. O arquivo de referência inclui os horários UTC dos sinais, três trades e suas métricas. [Roteiro e comandos da prova](engine/README.md)

### Aceite no servidor

- Instale e execute o status duas vezes para verificar a repetibilidade. Encerre a sessão RDP, entre novamente e confirme `TerminalHealthy = True`. Repita após o reboot em uma janela de manutenção. Confira que os serviços e portas de outras aplicações continuam com os mesmos proprietários.
- Registre o resultado da prova isolada no Windows antes de iniciar um Monitor operacional. As etapas operacionais restantes incluem a instalação e recuperação dos workers pelo SCM e o provisionamento das credenciais para a identidade do serviço de execução.
- A liberação de trading depende de paridade da campanha pelo console, restauro de checkpoint e SQLite, conciliação após falha e testes de ordens e fills com transporte de teste. A migração de uma conta em uso exige transferência explícita da responsabilidade pelo executor.

## Gerar o pacote a partir dos fontes

Para reconstruir o launcher e o executável portátil, use Roslyn do SDK .NET 8.0.134 e as reference assemblies .NET Framework 4.7.2. Defina `SYFRA_NETFX_REFS` se as referências estiverem fora da pasta padrão. O build confere o executável com `--check`. Use Python 3.11 ou superior, Git e Node.js 26.14.0 na máquina de build. O build extrai as revisões fixadas do Syfra e do zustmme em diretórios temporários e aplica os patches de paridade de terminal, Monitor e executor. O projeto reutiliza o checkout `../syfra` identificado por `syfraRevision` e `syfraPackageLockSha256` em `preview.json`. Prepare esse checkout com `npm ci` se as dependências estiverem ausentes. No diretório `syfra-windows`, execute:

```bash
python3 tools/build_desktop.py
python3 tools/build_release.py --syfra-source ../syfra --zustmme-source ../zustmme --standalone-output syfra.exe
python3 tools/build_desktop.py --check
python3 -m unittest discover -s tests
```

O empacotador obtém o ZIP oficial do Node para Windows x64 e verifica seu SHA-256. Para um build offline, forneça a cópia oficial com `--node-archive CAMINHO_DO_ZIP`. Distribua o `syfra.exe` produzido pela segunda etapa ou o ZIP completo em `artifacts/`. O build lê somente as fontes comuns necessárias e monta o ZIP com a lista em `tools/runtime-files.txt`, assets compilados e um manifesto SHA-256. Para exercitar as rotas do pacote em loopback, extraia o ZIP, defina `SYFRA_TEST_BUNDLE` como o caminho absoluto de `bundle/` extraído e rode `node --test terminal/server.test.mjs terminal/monitor-host.test.mjs` a partir do projeto.
