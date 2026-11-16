# Etapa 1 — Fundação reproduzível do Jarvis

## Entrega

Ambiente Python isolado, dependências fixadas por versão e hash, inicializadores
consistentes, diagnóstico offline, recuperação reversível e um repositório Git
próprio. Esta etapa não otimiza a latência do modelo nem certifica todas as funções
do assistente. As evidências abaixo distinguem instalação, contratos e uso real.

## Usar nesta máquina

A instalação Python e o runtime Electron já foram preparados e verificados nesta
pasta. Feche a instância antiga antes de abrir [2_INICIAR.bat](<2_INICIAR.bat>).
Para diagnosticar sem abrir a interface, execute [5_DIAGNOSTICO.bat](<5_DIAGNOSTICO.bat>).
Não é necessário reinstalar agora.

## Instalar uma cópia limpa no Windows

Pré-requisitos:

- **CPython 3.14 x64**, distribuição oficial com Tcl/Tk e Python Launcher.
  A instalação local foi validada com **3.14.10**; o lock não promete compatibilidade
  com Python 3.11/3.12/3.13/3.15, ARM64, Linux ou macOS.
- **Node.js com npm** para a janela Electron. A instalação local usou Node 24.19.0
  e npm 12.2.1; o CI está configurado com Node 22, mas não foi executado no GitHub.
- Git para versionamento; conexão HTTPS aos índices Python e ao download Electron
  durante a primeira preparação. O uso do modelo local exige Ollama/modelo à parte.

Na raiz do projeto, execute no Prompt de Comando:

```bat
1_INSTALAR.bat
6_INSTALAR_DESKTOP.bat
5_DIAGNOSTICO.bat
2_INICIAR.bat
```

O primeiro comando prepara Python com as dependências de voz e OAuth incluídas;
[3_INSTALAR_MICROFONE.bat](<3_INSTALAR_MICROFONE.bat>) é um alias de compatibilidade
para essa mesma instalação. Ele **não** baixa modelos, configura contas, instala
Ollama, seleciona dispositivos ou habilita permissões do Jarvis.

[Jarvis Central.bat](<Jarvis%20Central.bat>) encaminha ao inicializador normal: não
contém URL autenticada antiga, não executa um build empacotado desconhecido e não
abre automaticamente uma segunda interface legada.

## Dependências e limites da reprodução

- [requirements-win-py314.lock](<requirements-win-py314.lock>): 100 distribuições
  da aplicação, incluindo dependências transitivas, com versão exata e SHA-256.
- [requirements-bootstrap-win-py314.lock](<requirements-bootstrap-win-py314.lock>):
  pip, setuptools, wheel e packaging fixados; a união dos dois locks tem **103 nomes**.
- [tools/foundation.py](<tools/foundation.py>) instala somente na `.venv`, usando
  pip isolado, `--require-hashes` e `--no-deps`. O lock da aplicação usa também
  `--no-build-isolation`: srt 3.5.3 vem de fonte e usa o bootstrap fixado.
- [requirements.txt](<requirements.txt>), [requirements-voice.txt](<requirements-voice.txt>)
  e [requirements-connectors.txt](<requirements-connectors.txt>) descrevem faixas de
  manutenção. **Não são o comando de instalação reproduzível**; para isso use os locks.
- [package-lock.json](<electron_build/package-lock.json>) fixa o grafo npm.
  [6_INSTALAR_DESKTOP.bat](<6_INSTALAR_DESKTOP.bat>) usa `npm ci --ignore-scripts` e
  executa explicitamente apenas o instalador oficial do Electron. O download do
  binário Electron é separado das integridades npm e depende do serviço upstream.

Não há wheelhouse offline, assinatura própria de distribuição ou garantia de build
bit a bit. Os hashes verificam os artefatos Python escolhidos, não constituem uma
auditoria de segurança dos pacotes. Para atualizar dependências, resolva novamente,
revise versões/hashes e execute os testes antes de substituir os locks.

## Diagnóstico e recuperação

[2_INICIAR.bat](<2_INICIAR.bat>) verifica a `.venv` antes de abrir o app. Nunca usa o
Python global como fallback para executar o Jarvis. O diagnóstico verifica prefixo
isolado, Python 3.14 x64, versões esperadas, `pip check` e presença do runtime desktop.
O diagnóstico estendido adiciona importação isolada com Tcl, **sem construir App**.

```bat
.venv\Scripts\python.exe -I -B tools\foundation.py doctor --json
.venv\Scripts\python.exe -I -B tools\foundation.py doctor --smoke
```

Se o ambiente estiver ausente, quebrado ou divergente, feche o Jarvis e execute:

```bat
1_INSTALAR.bat
```

Se já corresponder ao lock, o instalador não altera pacotes. Para forçar a recriação:

```bat
1_INSTALAR.bat --recreate
```

O ambiente anterior é renomeado para `.venv-backup-<UTC>`, nunca apagado pelo
instalador. Em falha/interrupção tratada, a tentativa incompleta fica em
`.venv-failed-<UTC>` e o ambiente anterior é restaurado. Links/junctions de `.venv`
são recusados. Há repetição limitada de rename para bloqueios transitórios Windows.
Uma falha persistente de acesso, falta de espaço, queda do processo/energia ou
arquivos em uso ainda pode exigir intervenção; isso não é um backup completo da máquina.
Após queda abrupta, confira as pastas preservadas antes de nova tentativa; o
instalador não escolhe automaticamente qual backup recuperar.

A `.venv` quebrada encontrada originalmente foi preservada em
`.venv-backup-20261116T184734285361Z`. Não há motivo para removê-la durante esta entrega.
Dados e credenciais existentes não foram migrados, abertos ou removidos. Isso não
substitui um backup independente dos seus dados.

## Git próprio sem incluir dados pessoais

O Git agora pertence à raiz deste projeto, na branch **main**, sem remoto configurado.
O repositório ancestral do perfil Windows foi preservado. Não houve publicação ou push.

[.gitignore](<.gitignore>) exclui ambientes e backups, dados, relatórios gerados,
modelos, bancos SQLite, builds, binários, node_modules, configurações JSON da raiz,
credenciais e arquivos de sessão legados. Exclusão não remove arquivos do disco.

[tools/version_guard.py](<tools/version_guard.py>) usa um manifesto limitado de fontes:
raiz, diretórios conhecidos com um nível de arquivos e dois manifestos npm explícitos.
Não percorre pastas pessoais nem lê JSON da raiz. Procura alguns formatos de segredo
literal e mostra apenas os caminhos suspeitos, nunca os valores encontrados.

Para revisar e preparar alterações futuras:

```bat
.venv\Scripts\python.exe -B tools\version_guard.py
.venv\Scripts\python.exe -B tools\version_guard.py --stage
.venv\Scripts\python.exe -B tools\version_guard.py --index
git diff --cached --stat
git commit -m "Descreva a alteracao"
```

`--index` valida os blobs exatos que serão commitados. Caminhos não aprovados,
symlinks e conflitos são recusados antes de ler seu conteúdo. Não use `git add .`
nem `git add -f` para contornar a seleção. O detector é deliberadamente parcial:
**PASS não garante ausência de todos os segredos ou informações pessoais**. Revise
manualmente o conteúdo antes de configurar remoto ou publicar. Novos diretórios de
fonte precisam de atualização explícita do manifesto. Não há hook obrigatório nem
proteção contra alguém ignorar estes comandos.

## Validação realizada

| Verificação local | Resultado |
| --- | --- |
| Instalação Python real na `.venv` | PASS; 103 versões esperadas, nenhuma divergência |
| `pip check` | PASS |
| Importação offline + Tcl em dados/HOME temporários | PASS; sem App, contas, modelo ou dispositivos |
| Reexecução de `1_INSTALAR.bat` | PASS; reconheceu ambiente existente sem reinstalar |
| `5_DIAGNOSTICO.bat` | PASS; runtime Electron presente |
| Contratos foundation/native wrapper/version guard | **58 PASS**, zero skips, 2,361 s na rodada final |
| Contratos selecionados de capacidades na nova `.venv` | **236 PASS**, zero skips, 76,443 s; fontes de produção inalteradas durante a rodada |
| Instalação npm + Electron | PASS; 405 pacotes npm; sem abrir janela |

Reproduzir os testes offline selecionados:

```bat
.venv\Scripts\python.exe -B -m unittest tests.test_foundation tests.test_native_wrapper tests.test_version_guard -v
.venv\Scripts\python.exe -B tools\audit_ai_capabilities.py contracts
```

O teste de recuperação usa ambientes temporários e subprocessos simulados. Houve
uma rodada inicial com dois erros WinError 5 de rename; após adicionar retry limitado,
os 58 testes passaram. O wrapper nativo é testado com diretórios temporários,
processos/rede simulados, sem tocar a configuração legada real.

[O CI Windows](<.github/workflows/foundation.yml>) está configurado para instalação,
diagnóstico, essas suítes e preparação do Electron sem GUI. **Ainda não foi executado
em um runner remoto**; não é evidência de aprovação no GitHub.

## O que continua fora desta etapa

- Não foi feita uma nova sessão GUI completa, conversa com modelo, chamada Gemini,
  autenticação Google, captura de microfone ou reprodução em alto-falantes.
- Os 236 testes são contratos selecionados, não aprovação da suíte global nem prova
  de que um modelo completa todas as tarefas. A lentidão observada anteriormente
  continua sendo trabalho da etapa 2.
- Electron 31 e dependências legadas npm geraram avisos de depreciação. Esta entrega
  reproduz a versão existente; não fez atualização major nem auditoria de CVEs.
- O launcher oficial passa o token de sessão por ambiente, não pela linha de comando
  ou configuração persistida. **O fallback SEA legado ainda pode persistir a URL
  autenticada em sua configuração**, se acionado; não foi executado nesta validação.
  A instalação oficial não depende desse fallback. Isso não é uma garantia de que
  nunca existirá um token em disco.
- Modelos, arquivos de voz, contas, WebView2/pywebview opcionais e serviços externos
  exigem preparação própria. Módulos opcionais antigos ausentes no registry não
  foram implementados nesta etapa.
