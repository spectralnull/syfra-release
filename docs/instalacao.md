# Instalação

[Início](../README.md) · [Notas de versão](../CHANGELOG.md) · [Gerar os pacotes](distribuicao.md)

Escolha uma versão em [Releases](https://github.com/spectralnull/syfra-release/releases) ou use a pasta de saída do build local. Baixe o ZIP do seu sistema, `release.json` e `SHA256SUMS` da mesma versão. Compare o SHA-256 do ZIP com o valor de uma fonte confiável antes de abrir. Guarde os arquivos juntos. A primeira configuração pode precisar da internet para obter dependências e o motor AlgoMaker.

## Linux

Use Node.js 22.12 ou superior, npm e Python 3.11 ou superior. Extraia o ZIP Linux e mantenha `syfra`, `quantinsight-lite` e `zustmme` lado a lado. Na pasta que contém os três diretórios, execute os comandos abaixo. O pacote Linux contém os fontes e o arquivo de versões do npm.

```bash
cd syfra
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
npm ci
npm run dev
```

Abra o endereço local indicado pelo Vite. Consulte os [requisitos do motor, dos agentes e dos workers](../syfra/docs/operacao/operar-pesquisa.md#instalação-e-configuração) para executar pesquisas. Para instalar o [atalho do terminal](../syfra/docs/operacao/terminal.md#abrir-pelo-comando-syfra), use uma sessão gráfica com systemd de usuário.

## Windows Server x64

Use Windows PowerShell 5.1 x64, .NET Framework 4.8, armazenamento NTFS e uma conta administrativa para a instalação inicial. O pacote contém o Node do Windows. O instalador prepara o Python 3.11 x64 do produto, o CLI Codex e os serviços locais. O executor BingX fica disponível para configuração. O uso de contas reais exige autorização própria.

Para a **primeira instalação**, copie o ZIP Windows para a pasta de downloads. No [procedimento do instalador](../syfra-windows/deployment/README.md#envio-sem-elevar-o-usuário-ssh), comece no bloco do PowerShell administrativo. Use os valores abaixo e pule o envio por SSH se o ZIP já estiver na máquina.

| Campo do roteiro | Valor |
| --- | --- |
| `$src` | Caminho completo do ZIP Windows baixado |
| `$id` | Campo `windowsReleaseId` do `release.json` da distribuição |
| `$hash` | SHA-256 do ZIP Windows conferido em `SHA256SUMS` |

Mantenha a cópia protegida em Program Files e a comparação do hash antes da extração. Use o atalho **Abrir Syfra** e siga o [primeiro acesso](../syfra-windows/deployment/README.md#primeiro-acesso-por-rdp). Em uma máquina já em uso, consulte [saúde e recuperação](../syfra-windows/deployment/README.md#saúde-e-recuperação) antes de qualquer troca.

## macOS

Use um Mac com macOS 13 ou superior, Apple Silicon ou Intel, Python 3.11, Node.js 22.12 ou superior e Command Line Tools da Apple. Extraia o ZIP completo no Finder e abra **Instalar.command** com seu usuário, sem sudo. O instalador compila o aplicativo localmente. Abra **Syfra** em **~/Applications**. Veja os [requisitos e o procedimento de restauração](../syfra-mac/README.md).

## Antes de atualizar

Confira a versão ativa, o destino e o estado dos serviços. Preserve contas, bancos, histórico e proteções. Interromper a gestão local pode deixar ordens e posições abertas na corretora. Teste versões candidatas em uma instalação descartável antes de planejar uma troca.
