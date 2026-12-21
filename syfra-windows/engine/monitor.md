# Monitor de uma campanha existente no Windows

O terminal pode pausar a admissão de sinais de um Monitor compatível, alterar os métodos e retomá-lo na mesma campanha. O controle usa o diário SQLite e o estado do worker que atende à conta. Cada comando identifica a campanha e sua revisão. No Paper, identifica também a carteira. Posições e ordens já admitidas seguem com os métodos registrados na entrada, inclusive as proteções.

## Host do Monitor

Para consultar um Monitor já em execução, selecione o destino nas Configurações do desktop e use **Abrir 3:flow**. A sessão mostra os sinais da campanha, as posições e o extrato da carteira Paper ou da conta live selecionada. A aba **Actions** reúne os controles do Monitor.

O host nativo executa o Monitor comum do AlgoMaker para uma pesquisa concluída que já tenha controlador, registro de propriedade do destino e catálogo no servidor. Ele usa o worker real para as decisões, o livro do Paper e a publicação dos sinais. O primeiro uso requer os dados locais da campanha, a transferência de responsabilidade quando houver outro host operando a conta e a prova do motor no Windows descrita no [roteiro do motor](README.md).

Na pasta instalada, em PowerShell, use a identidade proprietária do runtime. O exemplo abaixo executa somente o Monitor da campanha Paper selecionada. O processo permanece em primeiro plano e Ctrl+C encerra esse host.

```powershell
$python = Read-Host "Python do venv homologado"
$root = Read-Host "Diretório base de estado das campanhas deste host"
$proof = Read-Host "Relatório JSON aprovado de engine/probe.py"
$wheel = Read-Host "Wheel Windows oficial usado na homologação"
& $python -I -B .\engine\monitor_host.py --state-dir $root --scope paper --proof $proof --wheel $wheel
```

O campo `--scope` também aceita, por exemplo, `bingx/mainnet/bingx-mainnet` e `bybit/mainnet/bybit-mainnet`. A habilitação de controles live requer que o executor responsável pela conta já esteja em funcionamento e publique sua capacidade para essa mesma campanha. A instalação em observação permite testar a interface antes da qualificação desses serviços. Iniciar o host do Monitor não provisiona uma carteira, uma campanha nem um executor na corretora.

Para consultar a capacidade observada, na pasta instalada:

```powershell
& $python -I -B .\engine\monitor_control.py --state-dir $root --scope paper status
```

Para a prova local de regressão com estado descartável e transporte de execução de teste, use o pacote com as duas árvores de runtime preparadas. Esses testes cobrem pausa, alterações, retomada e bloqueios entre processos. A suíte específica do Paper requer as dependências de motor e QuantInsight no venv.

```powershell
& $python -I -B .\tests\test_monitor_control.py -v
& $python -I -B .\engine\verify_paper.py
```

O caminho de primeira campanha Paper com o motor oficial 0.0.223 está documentado no [roteiro do desktop](desktop-campaign.md). Para retomar, o controlador confere a versão usada durante a criação. A prova dessa versão cobre a supervisão Paper.
