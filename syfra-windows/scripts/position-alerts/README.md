# Ponte de alertas para versões anteriores

A ponte atende somente instalações anteriores às notificações nativas. Não ative a ponte se o executor já controla a fila. A cópia legada usa o identificador confirmado da versão em `backend-id.txt`, junto ao `runner.py` no diretório protegido do serviço. A ausência, divergência ou invalidade desse identificador impede o envio. Preserve o arquivo fora do Git e das pastas graváveis pelo usuário comum.

## Operação e reversão

No PowerShell administrativo, verifique sem revelar credenciais ou emitir mensagens.

```powershell
Get-Service -Name SyfraPositionAlerts,SyfraSupervisor,SyfraWindowsTerminal
$base = 'C:\ProgramData\Syfra'
$reader = 'C:\Program Files\Syfra\position-alerts-ID\runner.py'
$py = (Get-Content "$base\installation.json" -Raw | ConvertFrom-Json).python
Get-Content "$base\state\notifications\observer.json"
& $py -I -B $reader status
& $py -I -B $reader check
```

O campo at está em segundos Unix. Com o Syfra ligado, espere atualização em até 20 segundos e watching ou sent. Na próxima operação natural, confira exatamente um evento no Discord por abertura ou fechamento e compare com o horário do registro reconciliado. Verifique pending, last e status. Investigue source ou error no leitor e retry ou failed na entrega. O leitor pausa com energia desligada, geração incompatível, ausência de execução, heartbeat vencido, mudança de backend ou manutenção. Não foi realizado desligamento, reinício ou operação de teste no Live.

Para desativar apenas a ponte, inclusive antes da manutenção autorizada que trará o sino nativo, use

```powershell
Set-Service -Name SyfraPositionAlerts -StartupType Disabled
Stop-Service -Name SyfraPositionAlerts
Get-Service -Name SyfraPositionAlerts
```

Preserve state\notifications inclusive discord.sqlite3, o ledger, WAL, histórico e proteções. O banco é compartilhado com a versão nativa. Verifique no sino o canal e as duas opções após a troca. Evite dois leitores simultâneos. Somente se o backend original estiver em uso e a ponte ainda for necessária, retome com Set-Service -Name SyfraPositionAlerts -StartupType Automatic e Start-Service -Name SyfraPositionAlerts. A fila recupera eventos elegíveis das últimas 24 horas. Não modifique serviços de negociação para reverter alertas.

## Reprodução offline

A partir de `syfra-windows`, execute `PYTHONPATH="$PWD/../syfra" python3 -B scripts/position-alerts/test_bridge.py` com dados temporários e transporte simulado.
