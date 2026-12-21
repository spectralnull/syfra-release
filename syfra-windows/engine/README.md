# Prova do motor nativo

Para uma instalação nova de Paper, o AlgoMaker publica o wheel **0.0.223 para CPython 3.11 x64 no Windows**. O syfra confere o hash publicado, as extensões do ambiente, o replay histórico, o MCP do motor e uma campanha Paper offline na própria máquina. O primeiro uso exige que as verificações terminem com sucesso. [Índice oficial de versões e SHA-256](https://algomakers-mcp.vercel.app/claude/simple/mm-engine/)

O botão **Preparar ambiente Paper** em **Configurações → Runtime** executa a preparação em uma nova pasta do perfil Windows. Ele usa o Git e o launcher `py.exe`, extrai a revisão indicada do seu checkout e confere o SHA-256 do motor antes de instalar. Para uma instalação manual, siga os passos abaixo.

1. Instale o CPython 3.11 x64 para o motor. O terminal usa o Node incluído na distribuição. Obtenha o checkout autorizado do QuantInsight 0.1.0 na revisão `ecdf601f4ea9e884054a9d67342042af2f311d88`. O assistente da prévia .5 aplica a extensão de candles 2h ao material exportado. Use **Preparar ambiente Paper** em uma pasta nova para atualizar um venv da prévia .4. Escolha uma pasta gravável para o venv e downloads. Os comandos abaixo usam o perfil Windows do operador.
2. Na raiz do pacote extraído, execute o instalador abaixo. Ele prepara o módulo QuantInsight de 2h e instala o wheel oficial, pandas e NumPy nas versões verificadas. O SHA-256 esperado do wheel é `e31e5b24209fea7732b0f9ccc824ffb0b77e6ac8582ddd06a391415f121614df`.

~~~powershell
$qi = Read-Host 'Caminho do checkout autorizado do QuantInsight'
$runtime = Join-Path $env:LOCALAPPDATA 'SyfraRuntime-2h'
.\Setup-SyfraPaperRuntime.ps1 -QuantInsightDirectory $qi -Destination $runtime
~~~

3. Em **Configurações** do syfra, selecione o Python e o wheel e ative a licença. Em **/pesquisa · Campanha Paper**, informe o mesmo SHA-256 e clique em **Validar motor**. O syfra salva a prova desse ambiente no perfil do operador.
4. Consulte o [roteiro da campanha Paper](desktop-campaign.md) para interpretar a tese, revisar parâmetros, iniciar e retomar o Monitor.

### Compatibilidade da versão

A referência Linux original é o AlgoMaker 0.0.219. O kit original contém o wheel manylinux, com SHA-256 `f8e0519c2ba9680b9617b879ac5584c63b6a7a20580a229915ccf034520be603`. Um operador que já possua a distribuição Windows oficial 0.0.219 pode continuar usando a prova de replay e MCP desse motor.

Para 0.0.223, o wheel Linux oficial tem SHA-256 `5e59f71eb61cd6790f22488f2e269dcb55557a24b5a94709b872ffc002740068`. Nessa versão verificamos os mesmos sinais, trades, métricas e decisões da referência Linux. A prova específica do Windows compila o modelo Liquidity Sweep, executa o Factory com **spawn** em estado temporário e lê o resultado no Monitor. O contrato sintético da fixture tem histórico insuficiente para os 30 dias de OOS. A prova exige o registro desse resultado, a identidade de campanha idêntica nos dois workers e o saldo Paper íntegro. A emissão da prova exige ainda que a distribuição local do MCP responda a `capacidades`.

### Diagnóstico por PowerShell

No PowerShell, a partir da raiz deste projeto, usando a identidade Windows que executará o motor:

```powershell
$python = Read-Host "Caminho completo de python.exe no venv do motor"
$wheel  = Read-Host "Caminho completo do wheel oficial do motor para Windows"
$hash   = Read-Host "SHA-256 esperado conforme o fornecedor"
& $python .\engine\probe.py --wheel $wheel --sha256 $hash --check-wheel
```

Uma vez instalado o motor no venv e disponível o MCP oficial, execute o teste completo. O caminho do relatório deve ter um diretório pai existente.

```powershell
& $python .\engine\probe.py --wheel $wheel --sha256 $hash --report "$env:TEMP\syfra-engine-proof.json"
```

Para a versão 0.0.223, o relatório inclui também o campo `paperCampaign` com a comparação de modelo, carteira e resultado dos dois workers. O código de saída zero com `scope=native-engine` e `status=passed` confirma importação, carregamento das extensões nativas, paridade do replay abaixo e a chamada MCP de leitura `capacidades` no grupo `generator`. Em caso de falha, o relatório registra a etapa e o erro. A porta padrão do motor local é 8348 e pode ser indicada com `--mcp-port`. O modo `--check-wheel` inspeciona nome, hash e metadados; o resultado tem `scope=artifact`.

## Referência de paridade

A fixture é a página pública Bybit Linear XRPUSDT de 15 minutos que o projeto QuantInsight arquivou em `tests/fixtures/structure_flow/bybit_xrpusdt_kline_20261127.json.gz`. O replay usa as 96 barras fechadas de 23 de novembro de 2026 UTC. O QuantInsight decodifica a página arquivada e o motor executa o RSI(14), com entrada comprada abaixo de 40, capital inicial de 1.000, valor por posição de 250 e saída após 8 barras. Os custos da prova são 0,055% taker, 0,02% maker e um ponto-base de slippage. Essa estratégia serve ao diagnóstico local.

Em `fixtures/linux-reference.json` ficam versões, hashes, sinais UTC, entradas e saídas, quantidade, PnL e métricas observados com o motor Linux. O comparador verifica os sinais e os horários exatamente, os valores por trade com oito casas e as métricas com a precisão retornada pelo motor. A tolerância absoluta entre plataformas é de 1e-8 para esses números. O backtest usa somente a fixture incluída. A homologação completa ainda requer uma campanha Factory/Monitor de ponta a ponta no servidor.

## Controle do Monitor

O [roteiro do Monitor](monitor.md) descreve como iniciar o host de uma campanha já preparada, consultar a capacidade e verificar as ordens simuladas do Paper.

Para testar os dois executores com transportes simulados a partir da pasta extraída, execute:

```powershell
& 'C:\SyfraRuntime\venv\Scripts\python.exe' -B .\tools\verify_monitor_execution.py --source .\runtime\syfra
```
