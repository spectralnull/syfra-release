# Manutenção da distribuição

Os fontes do Linux e dos quatro componentes são sincronizados como pastas irmãs. Faça correções de domínio na origem apropriada. Para atualizar a versão distribuída siga [a preparação](docs/distribuicao.md). Uma nova sincronização substitui os cinco diretórios com os fontes de origem. Incorpore as contribuições locais nas origens antes dessa etapa.

Preserve as orientações do [núcleo](syfra/AGENTS.md), do [Windows](syfra-windows/AGENTS.md) e do [macOS](syfra-mac/AGENTS.md) conforme a plataforma afetada. Confira os avisos de licença, os arquivos gerados, os testes e os hashes. Uma versão só deve ser marcada como homologada em uma plataforma com evidência da instalação naquele sistema.

Não importe históricos de desenvolvimento, perfis, contas, credenciais, alvos de deploy, logs ou configurações locais. Use testes offline e diretórios temporários. Preparar os pacotes não autoriza push, publicação, instalação, controle dos serviços ou operações financeiras.
