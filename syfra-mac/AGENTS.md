# Manutenção do Syfra para Mac

Use esta árvore para as adaptações de macOS. As regras de estratégia, carteira, risco, execução, autorização e reconciliação pertencem ao Syfra e aos contratos de seus motores. Corrija o domínio de origem quando solicitado e gere uma nova versão. Nunca edite o ZIP à mão.

## Atualizar a partir do Linux

Use os projetos irmãos `../syfra`, `../zustmme` e `../quantinsight-lite`. Confira a revisão de cada repositório e as mudanças locais. O build usa a lista pública de arquivos rastreados, lê os bytes de trabalho, respeita exclusões locais e registra os hashes. Novos arquivos de código precisam estar rastreados na origem. O kit leva também `LICENSE` e `THIRD_PARTY_NOTICES.md` do Syfra, `LICENSE` e `NOTICE.md` de cada componente e `LICENSES/MPL-2.0.txt` do QuantInsight Lite. Preserve a exceção do indicador Market Structure Shift. Não inclua credenciais, estado, bancos, relatórios particulares ou perfis do autor.

```sh
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
python3.11 -B -c 'import quantinsight; print(quantinsight.__file__, quantinsight.__edition__)'
(cd ../syfra && npm ci && npm run typecheck)
python3.11 -B tools/build.py --release
python3.11 -B tools/install.py --verify
python3.11 -B tests/contracts.py
python3.11 -B tests/smoke.py
```

O build produz `runtime.zip`, `runtime.sha256` e o kit da pasta `dist/` com seu SHA-256. Mantenha o runtime e seu hash juntos no repositório. A pasta dist é uma saída local. Cada novo pacote contém o próprio `manifest.json` com fontes, versões e hashes. Compare esses dados antes de promover qualquer pacote. Confira alterações nos arquivos novos e referências relativas, inclusive imports de exemplos usados pelo editor.

- `tools/web.mjs` compila os ativos de produção e as pontes HTTP do Syfra. `app/session.mjs` verifica cada requisição da janela, inclusive em conexões reutilizadas. Preserve a confirmação de origem e as autorizações independentes do executor.
- `tools/adapt.py` adapta somente uma cópia efêmera. Se uma âncora mudar, revise o contrato. Não relaxe uma validação de versão para fazer o pacote passar. `syfra_mac/pool.py` reinstala os adaptadores em cada processo spawn.
- `syfra_mac/launch.py`, `power.py` e `jobs.py` integram os serviços à sessão gráfica. Preserve escopo, locks, confirmação de energia e gestão das posições existentes. Teste revisão vencida, duplo clique, reinício, pausa e tentativas de controlar outra instalação.
- `engine.json` fixa o wheel oficial CPython 3.11 universal2. Ao alterá-lo, reveja os contratos de compilação, as versões declaradas, o MCP, o catálogo e a licença. O arquivo `tools/requirements.in` reúne as dependências do wheel, da execução e do QuantInsight Lite. Atualize os hashes com `uv pip compile --only-binary :all: --generate-hashes --python-version 3.11 --python-platform aarch64-apple-darwin tools/requirements.in -o requirements-arm64.txt` e repita com `x86_64-apple-darwin` para `requirements-x86_64.txt`, com MACOSX_DEPLOYMENT_TARGET=13.0.
- O teste de navegador opcional usa `PLAYWRIGHT_MODULE` e `CHROME_PATH` ao executar `tests/smoke.py`. O teste `tests/pool.py` usa o Python da versão com as dependências do motor. O workflow macOS exercita os dois tipos de Mac com usuário descartável.

## Aceite e reversão

Use instalações descartáveis sem contas reais. Confira a compilação Swift, a assinatura local, a origem do QuantInsight Lite, os módulos nativos do motor e o login isolado. Na janela, confira o replay da campanha, a importação de arquivos, o salvamento de um relatório e a retomada do layout. Crie uma carteira Paper de teste e confira a mesma regra, dados congelados, taxas e revisão no Factory e no Monitor. Confira a retomada após repouso e atualização, inclusive ausência de sinais vencidos. Registre separadamente o que foi comprovado no Mac e o que foi simulado em outro sistema. Para reverter, siga o [README](README.md). Nenhum teste autoriza ativar o Live, transferir contas ou enviar ordens.

Para repetir os testes de regressão da entrega com os projetos irmãos disponíveis, execute `python3.11 -B tests/regression.py` com o Python do motor 0.0.223 e as dependências do Mac ou um ambiente de teste equivalente. A suíte usa diretório temporário e simulações. Consulte [a evidência inicial](validation/2026-12-20.json) e registre uma nova para cada runtime entregue.
