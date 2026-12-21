# syfra para MacBook Pro · Factory e Monitor Paper

O Mac executa o syfra, o Factory, o Monitor, o AlgoMaker 0.0.219 e a QuantInsight. O painel abre no navegador e as campanhas e carteiras ficam no disco do Mac. Esta edição usa dados públicos da Bybit Linear e simula as operações na carteira Paper.

## Primeira abertura

1. Extraia todo o ZIP no Finder e guarde a pasta `syfra-mac`. Use um Mac Intel ou Apple Silicon com espaço para a VM, os históricos e as dependências. A configuração reserva 4 CPUs virtuais e 5 GiB de RAM enquanto ligada, com um disco virtual que pode crescer até 48 GiB. Em Apple Silicon a emulação x86_64 aumenta o tempo de instalação e de mineração.
2. No Terminal do Mac, instale os pré-requisitos com Homebrew. Se precisar instalar o Homebrew, use o instalador da página oficial. [Homebrew](https://brew.sh/) · [Lima em Macs de arquiteturas diferentes](https://lima-vm.io/docs/config/multi-arch/)

   ```sh
   brew install lima qemu lima-additional-guestagents
   ```

3. Abra **Abrir syfra.command** na pasta extraída. Também pode executar `bash "./Abrir syfra.command"` no Terminal aberto nessa pasta. A primeira abertura baixa a imagem Debian 12 e as dependências, compila o painel e inicia os serviços. Mantenha o terminal aberto até o navegador mostrar o syfra. Nas aberturas seguintes, use o mesmo iniciador para retomar a instalação.
4. Em **Settings**, preencha **Chave de licença** com a licença AlgoMaker do destinatário e clique em **Ativar licença**. Em **Execution → Paper → Create paper wallet**, informe um ID, como `00-paper-wallet`, e o capital inicial em USDT. Para continuar uma carteira existente, selecione-a e use **Resume recorded wallet**.

## Pesquisa e campanha

Para interpretar teses com Codex, faça o login **dentro da VM**. No Terminal do Mac, execute o comando abaixo, abra a página indicada e conclua o login com sua própria conta. Use **Settings → /pesquisa** para selecionar **Codex** e o **MCP oficial do AlgoMaker**.

```sh
limactl shell --workdir=/ syfra-paper-0219 bash -c '"$HOME/.local/share/syfra-mac/bin/codex" login --device-auth'
```

No rodapé do syfra, execute `/pesquisa`. Um exemplo para começar com um único contrato é:

> Use a SMA Crossover Long + RSI MA da QuantInsight em candles fechados de 2h. Mantenha os parâmetros da versão 1.0.0 e a saída original por ATR, alvo de 3R e breakeven em 1R. Teste BTCUSDT perpétuo da Bybit nos últimos 30 dias UTC completos fora da amostra. Use 2 núcleos no Factory. Encaminhe ao Monitor Paper apenas se atender aos critérios da campanha. Use a carteira Paper selecionada.

Confira a carteira e o perfil efetivo no recibo. Acompanhe ou retome a campanha em **2:research → Actions**. O Factory testa o histórico. O Monitor acompanha os setups aprovados. **3:flow → Signals** mostra as avaliações e os sinais. O histórico, as aprovações e as entradas dependem dos dados e critérios da pesquisa. O uso de dados da Bybit, a instalação das dependências e o acesso ao agente exigem internet.

Se preferir Claude, instale o CLI opcional e autentique sua conta na mesma VM. Depois, selecione **Claude** nas configurações de pesquisa.

```sh
limactl shell --workdir=/ syfra-paper-0219 bash -c 'bash "$HOME/syfra-kit/guest-install.sh" claude'
limactl shell --workdir=/ syfra-paper-0219 bash -c '"$HOME/.local/share/syfra-mac/bin/claude" auth login'
```

## Fechar, retomar e verificar

Fechar o navegador mantém os workers na VM. Para desligar, pause o Monitor e o Factory em **Actions**, abra **Parar syfra.command** e confirme. O desligamento e o repouso do Mac interrompem o acompanhamento de mercado. Abra **Abrir syfra.command** para voltar, selecione a carteira e confira os workers em **Actions**.

O estado fica na instância Lima `syfra-paper-0219`, em `~/.local/state/syfra-mac` dentro do Debian. Guarde a VM para retomar as carteiras. Cada instalação começa com dados próprios. O ZIP contém o motor e os fontes do terminal e dos workers. A licença do AlgoMaker e a conta do agente são configuradas no destino.

Para verificar o motor, o Factory e o Monitor com dados de teste em um diretório temporário:

```sh
limactl shell --workdir=/ syfra-paper-0219 bash -c 'bash "$HOME/syfra-kit/guest-smoke.sh"'
```

Para consultar os serviços da instalação:

```sh
limactl list
limactl shell --workdir=/ syfra-paper-0219 journalctl --user -u syfra-mac-backend -u syfra-mac-gateway -n 40 --no-pager
```

O painel usa a porta local 18473. Se ela já estiver em uso, libere-a e abra o iniciador novamente. Em caso de download interrompido, repita a abertura da mesma pasta.
