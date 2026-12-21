# Syfra para macOS

O [Syfra](https://github.com/spectralnull/syfra-release/tree/main/syfra) foi originalmente desenvolvido para Linux. Este repositório contém a versão nativa para **macOS**. A versão nativa para Windows fica em [syfra-windows](https://github.com/spectralnull/syfra-release/tree/main/syfra-windows).

O Syfra.app abre o terminal em uma janela AppKit com WebKit. O servidor Node e os processos Python rodam no próprio Mac. O [launchd da sessão do usuário](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html) supervisiona o painel, o Factory, o Monitor e os executores. A instalação dispensa VM, Lima, Docker e systemd.

## Instalar

Você precisa de um Mac com macOS 13 ou superior, Apple Silicon ou Intel, Python 3.11, Node.js 22.12 ou superior, Command Line Tools da Apple e internet na instalação. A compilação usa a arquitetura nativa da sessão. Em Apple Silicon, abra o Terminal sem Rosetta.

1. Se faltarem as ferramentas da Apple, execute `xcode-select --install` e aguarde a conclusão. Se usar [Homebrew](https://brew.sh/), instale os demais requisitos com `brew install python@3.11 node`.
2. Extraia o ZIP completo no Finder. Também pode usar o checkout deste repositório com `runtime.zip` e `runtime.sha256`.
3. Abra **Instalar.command** ou execute `bash Instalar.command` dentro da pasta. Use o seu usuário, sem sudo. O instalador baixa o [AlgoMaker](https://algomakers-mcp.vercel.app/claude/simple/mm-engine/) 0.0.223 universal2, verifica os hashes, instala as dependências em um ambiente privado e compila o aplicativo para o Mac.
4. Abra **Syfra** em **~/Applications**. O menu **Syfra → Abrir dados e logs** mostra os arquivos dessa instalação. Se o serviço local reiniciar, use **Janela → Reconectar ao painel**.

O ZIP contém o painel compilado, as APIs e os fontes de execução. O instalador compila o aplicativo localmente e aplica uma assinatura ad hoc. A distribuição ainda aguarda homologação em Macs físicos. Ela não inclui assinatura Developer ID nem notarização.

## Primeiro uso

- Em **2:research**, abra **Nova pesquisa** para escrever as regras. Se a campanha tiver avaliações gravadas, use **Actions → Replay → Reproduzir campanha**. A mesa **1:market** começa vazia.
- Para pesquisar, confira a licença AlgoMaker em **Settings**. Se for usar Codex, instale o CLI nativo, por exemplo com `brew install --cask codex`, e abra **Conectar Codex.command**. O login fica no perfil do Syfra. O agente recebe uma pasta temporária e as permissões MCP do pedido. Se o CLI ou o isolamento do macOS estiver indisponível, o pedido devolve um erro. O painel continua disponível.
- Para operar em Paper, use **Ligar** e confirme. Em **Settings → Execution → Paper**, crie uma carteira. Selecione a carteira na barra superior, abra **Nova pesquisa** e confira o recibo antes de iniciar a campanha. A mineração usa dados da Bybit. A licença e o acesso aos dados são verificados separadamente.
- O controle do Monitor aceita pausa, edição dos métodos compatíveis e retomada. As regras da nova entrada dependem da campanha selecionada. O controle geral de energia abrange todas as contas e mantém o painel disponível para religar os serviços.

**Fechar a janela mantém os serviços da sessão.** Desligar, reiniciar, encerrar a sessão ou deixar o Mac entrar em repouso pode interromper a gestão local. Ordens e posições podem continuar abertas na corretora. Ao retornar, confira o estado do executor, a última conciliação, as posições e as proteções antes de autorizar entradas.

### Contas e dados

O perfil nasce sem contas cadastradas, campanhas importadas ou autorização Live. Nenhuma credencial, licença, chave de corretora ou sessão do autor acompanha a distribuição. A pesquisa e a instalação não autorizam ordens. Não vincule uma conta já gerida por outra máquina sem concluir a transferência de responsabilidade.

Os arquivos privados ficam em `~/Library/Application Support/Syfra/`.

| Pasta ou arquivo | Conteúdo |
| --- | --- |
| `state/` | Campanhas, decisões, carteira Paper, controles, sessões e dados por conta |
| `state/live/` | Histórico de execução, registros das contas e token local de autorização `control.token` |
| `config/syfra/execution.env` | Credenciais fornecidas no próprio Mac, com permissão 600, conforme o adaptador da conta |
| `agents/codex/` | Login separado do agente de pesquisa |
| `logs/` | Diagnósticos privados dos processos locais |
| `releases/<id>/` | Código e ambiente Python de cada instalação |
| `cache/` | Wheel do AlgoMaker verificado |

A janela recebe uma sessão privada do servidor em `127.0.0.1:18474`. Abrir o endereço solto em outro navegador não autenticará o usuário. O token de execução é independente da sessão do painel. Guarde-o em privado.

Consulte [operação e autorização](https://github.com/spectralnull/syfra-release/blob/main/syfra/docs/operacao/operar-execucao.md) para os contratos de Paper, Bybit e BingX. No Mac, use os diretórios da tabela e os controles do aplicativo. Os comandos systemd do guia são específicos do Linux. Comece com Paper e valide localmente as dependências antes de considerar Live.

## Atualizar e voltar à versão anterior

Confirme que a interrupção é segura para todas as contas. Confira posições, ordens e proteções na corretora. Use **Desligar** no painel, aguarde o encerramento dos serviços e feche o aplicativo. Faça uma cópia privada da pasta de dados com os processos parados. Execute **Instalar.command** da nova versão. O instalador recusa a troca com os serviços em execução e conserva a cópia anterior do aplicativo na pasta da respectiva versão.

Para reverter, repita a conferência e a parada. Identifique a versão anterior com `ls "$HOME/Library/Application Support/Syfra/releases"`. No Terminal, dentro da pasta do instalador, execute `bash Instalar.command --restore ID`, substituindo `ID` pelos 16 caracteres da pasta anterior que contém `Syfra.app`. O procedimento troca o aplicativo e seu ambiente. Preserva os dados atuais. Verifique compatibilidade, histórico e conciliação antes de religar os serviços. Evite restaurar um banco antigo sobre eventos mais recentes.

## Desenvolvimento e testes

O processo de instalação usa o pacote pronto. Para atualizar esse pacote a partir dos repositórios irmãos, veja o [guia de manutenção do repositório](https://github.com/spectralnull/syfra-release/blob/main/syfra-mac/AGENTS.md). É possível conferir a integridade local no diretório do instalador.

```sh
python3.11 -B tools/install.py --verify
```

A distribuição foi verificada no Linux com simulações offline, incluindo criação de carteira Paper, autorização, preservação das proteções, controle de serviços e restauração. As verificações do aplicativo, do launchd e do motor no próprio macOS estão no [workflow nativo](https://github.com/spectralnull/syfra-release/blob/main/.github/workflows/macos.yml). Nenhum teste concede autorização financeira.

## Licença

O código original do Syfra para macOS está sob a [licença MIT](LICENSE). Copyright (c) 2026 SPECTRALNULL.

O código próprio do zustmme e o código autorizado do QuantInsight Lite usam MIT. No Lite, o arquivo `engine.py` de Market Structure Shift conserva a MPL-2.0. Dentro de `runtime.zip`, consulte `LICENSE` e `NOTICE.md` de cada projeto e `quantinsight-lite/LICENSES/MPL-2.0.txt`. As demais dependências, os dados e o motor AlgoMaker mantêm seus próprios termos. O kit inclui os [avisos de terceiros](https://github.com/spectralnull/syfra-release/blob/main/syfra/THIRD_PARTY_NOTICES.md) e a licença da fonte Fira Code.
