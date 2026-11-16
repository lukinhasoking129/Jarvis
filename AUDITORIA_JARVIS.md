# Jarvis — auditoria do incremento e alcance das evidências

## 1. Escopo e critério de aprovação

Esta auditoria distingue **contrato implementado**, **teste automatizado**, **execução
real** e **limitação não validada**. O incremento acrescenta política comum de ferramentas,
memória revisável nas três rotas, perfil de apresentação, central cinematográfica,
análise estática, Jobs locais limitados e orientação do Vincular ao Celular. O guia de
uso e os orçamentos estão em [EVOLUCAO_JARVIS.md](<EVOLUCAO_JARVIS.md>).

**Revisão atual:** 447 testes em 23,890 s, `OK (skipped=1)`, sintaxe de 75 fontes e
`pip check` aprovados; janela de memória com 26 testes e nove layouts aprovados,
sem erros de finalização Tk. Não houve inferência real ou validação de serviços externos.
Os detalhes e limites estão na seção 4.1 e no [guia de memória](<GUIA_MEMORIA.md>).

**Fechamento histórico anterior à revisão de memória, sem PASS global:** a suíte teve **388 testes em 23,344 s,
`OK` com 1 skip**; compilação das 64 fontes selecionadas e `pip check` passaram. As duas
receitas reais terminaram sequencialmente em Jobs limitados, sem retry. A tentativa de
evolução continua inconclusiva, a GUI falhou por timeout e a validação visual e web é
parcial. As seções 4 e 5 separam resultados atuais e históricos, sem promover um PASS
anterior a aprovação automática desta versão.

Não há afirmação de validação cloud Gemini, hardware de áudio, pareamento ou funções do
iPhone. Tampouco há treinamento de pesos, autoedição, shell livre, agentes Codex/Claude,
rotina diária de pesquisa ou fallback local/cloud integrado.

## 2. Correção original de áudio preservada

### Causa reproduzida de `metadata_errors`

[2_INICIAR.bat](<2_INICIAR.bat>) usa o Python da `.venv` do projeto. No ambiente que
falhava, Faster Whisper 1.2.1 passava este argumento ao abrir áudio:

```python
with av.open(input_file, mode="r", metadata_errors="ignore") as container:
```

O PyAV 19.0.2 não o aceita, produzindo:

```text
open() got an unexpected keyword argument 'metadata_errors'
```

A falha foi reproduzida com WAV em memória, sem microfone nem download de modelos. Não foi demonstrado defeito do pip ou versão alpha do Python.

Correção em [requirements-voice.txt:13–16](<requirements-voice.txt#L13-L16>):

```text
faster-whisper>=1.2.1,<1.3
av>=16.1,<17
```

Ambiente verificado no reparo: Python 3.14.7, Faster Whisper 1.2.1 e PyAV 16.1.0.
[test_local_stt.py](<tests/test_local_stt.py>) exercita o decoder real e a normalização
`pt-BR`/`pt_BR` → `pt`, além de CPU/int8. Para a instalação já corrigida basta iniciar
pelo launcher; não é necessário apagar os dados ou recriar o ambiente. A instrução de
reaplicação, em instalação equivalente e com Jarvis encerrado, é:

```powershell
.\.venv\Scripts\python.exe -m pip install "faster-whisper>=1.2.1,<1.3" "av>=16.1,<17"
.\.venv\Scripts\python.exe -m pip check
```

### Outros reparos históricos

- [local_runtime.py](<local_runtime.py>) mantém construção, envios e shutdown dos
  providers no mesmo worker/event loop; não cria um loop por mensagem.
- [engine_pipeline.py](<local_providers/engine_pipeline.py>) liga callbacks reais de
  texto, transcrição e áudio, preserva texto com leitura desligada e não anuncia pronto
  quando falha conexão/warmup. Os IDs de tool calls são preservados no protocolo.
- Piper produz WAV com cabeçalho/dados, não PCM cru disfarçado de WAV; entrada WAV válida
  não precisa ser reencapsulada. Falha de captura não deve desabilitar texto.
- A parada não faz `join` bloqueante na thread do Tk. A seleção local reconhece o rótulo
  completo, e o handle tem um proprietário para cleanup.
- [sqlite_storage.py](<sqlite_storage.py>) fecha explicitamente conexões ao sair do
  contexto. O context manager nativo do SQLite faz commit/rollback, mas não as fecha;
  os antigos 44 erros `WinError 32` foram falhas corrigidas, não testes aprovados.

Esses reparos não substituem uma validação presencial de microfone, saída, eco e ruído.

## 3. Contratos conferidos no incremento atual

### Política, confirmação e cancelamento

[session_policy.py](<session_policy.py>) contém snapshots imutáveis de permissões e
schemas e decisões `permitir`, `pedir_confirmacao` ou `recusar`. O preflight é puro:
não faz I/O, não mostra confirmação e não executa ferramenta. O dispatcher local em
[jarvis.py](<jarvis.py>), o pipeline em
[engine_pipeline.py](<local_providers/engine_pipeline.py>), o Live em
[live_audio.py](<live_audio.py>) e o fluxo de propostas Econômico usam a política.

Antes do primeiro efeito de um lote, são conferidos nomes declarados, JSON finito,
limites de estrutura/tamanho, tipos, campos obrigatórios, enums, restrições suportadas,
deduplicação por turno, cotas e domínio/evidência das propostas. A política valida o
**subconjunto explícito do projeto**, não toda a especificação JSON Schema; keywords
não suportadas são recusadas. O contexto resultante reserva orçamento e fingerprints
antes de confirmar/executar. Isso substitui a antiga limitação do preflight somente
estrutural; não é correto descrever a versão atual como se validasse apenas JSON bem
formado.

Efeitos locais e esquecimento exigem confirmação por chamada; inspeções somente leitura
podem dispensá-la. As ferramentas mantêm validação de domínio no dispatcher. Um lote
pré-validado pode falhar em execução: é sequencial, **não atômico** e não desfaz efeitos
anteriores. O histórico local conserva somente turnos completos, sem apresentar uma
conversa parcial falhada como turno concluído.

[operation_guard.py](<operation_guard.py>) mantém cancelamento cooperativo por chamada,
com checkpoints após esperas/lookups e antes de efeitos protegidos/commit. Isso não
mata threads nativas, desfaz comandos iniciados ou elimina toda corrida. O encerramento
forçado de uma árvore de Job é outro mecanismo, descrito abaixo.

### Aprendizado, migração e exclusão

[learning.py](<learning.py>) adapta chamadas de escrita do modelo a propostas pendentes
para os nove tipos de [memory.py](<memory.py>): preferência, projeto, lembrete, rotina,
aprendizado e quatro tipos SQL (`sql_tabela`, `sql_relacao`, `sql_consulta`, `sql_regra`).
Não há gravação ativa por mera sugestão do modelo. O cadastro manual do usuário continua
sendo uma operação explícita do editor.

- Evidência: substring literal da entrada confiável do turno, 8–500 caracteres após
  retirar espaços nas pontas. Não aceita correspondência só por normalização de caixa,
  Unicode ou espaços internos, nem conteúdo de ferramenta ou resumo do modelo.
- Local: texto digitado/STT de entrada. Econômico: texto digitado; a GUI desabilita
  aprendizado se houver áudio, inclusive junto de texto. Live: apenas transcrição de
  entrada já recebida naquele turno; falta/atraso gera recusa, não replay posterior.
- Origem, sessão e turno são persistidos. A conclusão/interrupção Live renova o contexto
  transitório, cotas e deduplicação. Tarefas preparadas conservam entrada/contexto e evento
  de cancelamento próprios, sem usar o texto do próximo turno. O receptor continua ativo
  enquanto uma ferramenta espera confirmação; interrupção/parada alcança os checkpoints
  e a saída do receptor cancela/aguarda suas tarefas, sem prometer matar workers nativos.
  Reconexão retira tarefas/contexto antigos antes de um novo turno; até oito lotes podem
  aguardar e exceder o teto encerra a sessão. A reserva do lote precede até o agendamento.
- Até 2 tentativas por turno, 100 pendentes, 200 finalizadas e 200 revisões recentes;
  títulos até 120 caracteres e conteúdo até 1.000, ou 4.000 para SQL. Campos adicionais
  de lembrete/rotina também são validados.
- Aprovação humana, upsert da memória e revisão/status são uma transação SQLite.
  A citação comprova proveniência textual, não a correção da interpretação.

A migração cria backup SQLite consistente, único e anterior às alterações, incluindo
WAL confirmado; erro de backup aborta a migração. Não apaga memórias antigas nem lhes
atribui evidência retroativa. Bancos e backups não são criptografados. Esquecer remove
logicamente memória e propostas/revisões associadas identificadas pela aplicação;
não garante expurgo de páginas livres, WAL, backups, cópias do SO ou dados já enviados
à nuvem. Histórico retido é limitado, não trilha forense perpétua.

### Perfil e interface cinematográfica

[personality.py](<personality.py>) valida os seis campos e até 2.500 caracteres, grava
por substituição atômica e preserva perfil inválido até restauração explícita. O composer
é comum às três rotas e subordina o estilo às regras; não concede permissões ou ferramentas.

[cinematic_ui.py](<cinematic_ui.py>) reorganiza uma única root/App em central, painel ou
compacto, com Escape e movimento reduzido. Consulta memória sob demanda com fila para a
thread Tk, snapshot limitado e páginas de 150 registros/150 arestas. As arestas são
associações **derivadas de tipo/origem literal**, não relações semânticas descobertas.
Até dados `sql_relacao` são registros, não grafos inferidos. Detalhes e histórico vêm da
base. Uma cadeia de timer limita animação a até 20 fps, reduzindo atividade em repouso,
oculta ou com movimento reduzido; não é garantia de consumo de CPU.

### Análise estática e manifesto

[analysis_workbench.py](<analysis_workbench.py>) separa evidência de inferência/limitação.
Analisa AST Python e heurísticas textuais, texto de documentos, HTML/CSS estático,
cabeçalhos/seções/imports/exports/strings de PE e metadados selecionados de HAR/JSON.
Não executa o alvo, desassembla, prova equivalência, faz OCR, renderiza JS, captura
tráfego, usa hooks, repete requisições ou contorna proteção. ELF/Mach-O são reconhecidos
como não suportados. PDF textual depende de parser confiável disponível; DOCX limita-se
ao XML do corpo. HAR/JSON exige opt-in e redige campos sensíveis; não é captura completa.

[input_manifest.py](<input_manifest.py>) recebe arquivos explícitos, até 500/50 MB,
com orçamento cumulativo de 8 MB para texto e 32 MB para binários. Recusa travessia,
links/hardlinks/reparse conhecidos, diretórios de dependências/controle de versão,
nomes sensíveis e JSON não autorizado; revalida identidade, tamanho e hash na leitura.
O subprocesso usa `python -I` e caminho absoluto do analisador confiável, sem importar
módulos do alvo. Limites incluem 200 mil caracteres, 25 mil nós AST, 5 mil evidências e
20 MB de relatório. Manifesto/hash não são sandbox de filesystem nem prova contra toda
troca adversarial de arquivos.

### Supervisor de processos

[job_supervisor.py](<job_supervisor.py>) usa Job Objects reais no Windows: cria suspenso,
aplica limites e associação antes de retomar, sem fallback sem confinamento. Há uma
tarefa ativa e quatro em espera. Receitas GUI de [app_panels.py](<app_panels.py>):

| Receita fixa | Prazo | Memória do Job | CPU |
| --- | ---: | ---: | ---: |
| Testes Python confiáveis | 300 s | 2.048 MiB | 25% hard cap |
| Compilar fontes | 600 s | 2.048 MiB | 25% hard cap |
| Analisar arquivos estaticamente | 60 s | 512 MiB | 25% hard cap |

Prioridade abaixo do normal, `KILL_ON_JOB_CLOSE`, ambiente reduzido sem herdar chaves,
proxies ou `PYTHONPATH`, HOME/AppData/TEMP próprios. Conversar cancela tarefas e espera
ack de encerramento até 2 s; sem ack, nova inferência não inicia. Logs de 1 MB e artefatos
de 20 MB são **monitorados**, não quota rígida de disco. Retém até 20 tarefas, com limpeza
segura quando possível. Os caminhos de snapshot em recibos podem deixar de existir após
limpeza; o recibo não garante retenção permanente dos artefatos.

Job Object não bloqueia leitura de outros arquivos nem rede com a conta do usuário.
Não é sandbox de segurança, contêiner ou VM. Testes executam código confiável aprovado;
`compileall` não importa o alvo. Não existe shell livre, instalação automática ou agente
Codex/Claude. O seletor inclui fontes Python de raiz, testes e providers e somente o
helper [validate_cinematic.py](<tools/validate_cinematic.py>) necessário aos testes de
layout, não todos os validadores de modelo em `tools/`. Os limites do Job não limitam
o serviço Ollama separado.

### Pesquisa e iPhone

[web_research.py](<web_research.py>) mantém HTTPS público/443, valida todos os resultados
DNS e redirects e fixa IP validado com TLS/SNI original. Sem proxy/cookies/JavaScript,
2 saltos/turno, 12/sessão e 24/dia UTC; falhas/redirects contam. Cache 20/600 s, corpo
400 mil bytes, intervalo 1 s, cooldown de falha 30 s ou 429 por 300 s, sem retry automático.
Prazo 15 s/socket até 8 s não domina um `getaddrinfo` bloqueado do Windows; cancelado ou
expirado não inicia novo connect protegido ao retornar.

No pipeline, web é opt-in por execução e confirmada por consulta/URL; o modelo só lê
URLs retornadas naquela sessão. O botão humano **Ler URL pública (confirmar)** admite
URL explícita sem busca prévia, com a mesma barreira de transporte/cotas, sem enviar os
arquivos selecionados. É uma rota humana distinta, não URL livre para o modelo. O modelo
pode incluir contexto privado no texto da consulta: a confirmação deve ser lida. Depois
de iniciar pesquisa, ações não somente leitura e propostas ficam bloqueadas naquele turno
local. Fonte/hash de trecho não comprovam verdade ou isolamento entre turnos.

[phone_link.py](<phone_link.py>) detecta instalação/versão e presença de driver BLE e
abre a UI oficial mediante ação humana. Não pareia iPhone nem usa API privada para
mensagens/chamadas/notificações. Detecção não muda essas funções de "não testado" para
"funciona"; consultar requisitos não é testar compatibilidade do aparelho.

## 3A. Revisão de memória, frontend e modo autônomo local

### Causas concretas corrigidas

- O contexto local era ligado antes da criação do novo `LocalAssistant`: a primeira
  sessão podia ficar sem recuperação/evidência; reiniciar podia usar o assistente anterior.
- A inbox compartilhada com Gemini era alterada pelo checkbox local; agora a sessão local
  recebe uma `LearningInbox` separada e não muda a política Econômico/Live.
- A contagem anti-loop reiniciava por lote, não por entrada, usava a chave errada de
  argumentos e anunciava sucesso em falhas. Agora conta entradas sem ferramentas,
  preserva quotas entre lotes e distingue os resultados reais.
- Recibos de duplicatas não distinguiam aprovação histórica de conteúdo ativo. Agora
  `status`, `proposal_status`, `memory_active`, `proposal_id` e `memory_id` são separados.
- Um import ausente podia causar `NameError` na composição do perfil Live. O compositor
  de personalidade validado foi restaurado; prompts de memória são curtos e específicos
  da rota, sem inventário imaginário de ferramentas.
- A interface anterior usava APIs inexistentes, alterava o tema global e misturava abas.
  A nova janela usa APIs reais, estilos próprios, I/O por fila e três abas explícitas.

### Contratos atuais e limites

[GUIA_MEMORIA.md](<GUIA_MEMORIA.md>) explica cadastro manual, ensino por conversa,
revisão, correção, recibos e esquecimento. A memória é SQLite recuperável, não treino
contínuo de pesos. Normal local e Gemini produzem pendências; o autônomo somente local
pode autoaprovar sete tipos seguros após validação. Lembretes/rotinas e itens sujeitos
à revisão não são autoativados. Alterações anteriores ficam auditadas numa transação
com a proposta/memória, com poda do histórico terminal a 200 e fila pendente até 500.

Deduplicar não reativa propostas rejeitadas, substituídas ou pendentes ao ligar o modo
autônomo. Memória manual equivalente pode retornar `unchanged` sem ID de proposta nem
aprovação inventada. Eventos só anunciam novas propostas confirmadas; falha ao notificar
não transforma um commit bem-sucedido em gravação falha. A evidência original não é
substituída pela de uma chamada duplicada.

O perfil da GUI mantém `qwen2.5:7b`, contexto 4096, CPU com quatro threads, saída 256
por geração e API Ollama nativa explicitamente selecionada. Solicita retenção `24h`
no autônomo e `2m` no normal; parar tenta descarregar. Não garante uso menor de RAM,
inicialização instantânea ou maior inteligência. O engine passa temperatura explícita,
portanto o valor default do provider não é uma promessa da temperatura efetiva.

O anti-loop conta uma entrada por turno (inclusive sem ferramenta), limita 50 entradas
por sessão, três entradas consecutivas iguais e três chamadas por nome/turno; o motor
impõe limites adicionais. Isso não prova ausência de todo loop. O estado da GUI não é
restaurado automaticamente por uma transação global de cache/guardian; utilitários de
persistência existentes não comprovam retomada após reboot.

Web autônoma mantém HTTPS/DNS-pin/TLS e cotas 5/50/200; normal 2/12/24 com autorização
por consulta. O fallback Gemini de busca é placeholder, não um serviço integrado.
Não há transferência automática local↔Gemini nem pesquisa contínua em background.

**Consolidação suspensa:** [memory_consolidator.py](<archive/cleanup_2026_11_13/legacy/memory_consolidator.py>) usa campos
incompatíveis do histórico atual e não foi demonstrada atomicidade das alterações.
O timer das 03:00 foi retirado e os atalhos não chamam o módulo contra o banco real.
Não execute a CLI em dados reais esperando migração/recuperação validada.

O dispatch registra metadados de ferramenta e bloqueios em JSONL, sem usar os helpers
antigos que gravavam prompt/evidência/argumentos completos. Logs antigos podem conter
material privado; o banco conserva citações por auditoria. Métricas são resumo limitado
(até 1000 eventos legíveis), não qualidade ou auditoria completa. Utilitários de logging
não foram integralmente revalidados para todo uso/concorrência; não se afirma privacidade
universal ou uma nova garantia de thread-safety.

O armazenamento normaliza whitespace inclusive no conteúdo SQL: é contexto textual,
não cópia exata de scripts. Essa limitação não foi alterada nesta revisão; use arquivos
autorizados para código que precise conservar literais, comentários e quebras de linha.

### Ensaio autônomo anterior: preservado, não aprovação atual

[VALIDACAO_AUTONOMO.json](<archive/cleanup_2026_11_13/history/VALIDACAO_AUTONOMO.json>) registrou startup 24,56 s,
turnos de 172,42 s e 44,54 s, timeout no turno web e sucesso geral falso. A verificação
pós-cleanup de dados temporários não comprovou memória criada. Isso **não permite
concluir que o pipeline estava correto** nem prova uma causa única para o aprendizado
não persistido. A revisão atual testa persistência/rollback em SQLite temporário;
testes determinísticos não substituem novas respostas do modelo real.

## 4. Revisão atual de memória/frontend e evidências anteriores

### 4.1. Revisão atual — contratos e interface, sem inferência real

[VALIDACAO_REVISAO_MEMORIA.json](<archive/cleanup_2026_11_13/history/VALIDACAO_REVISAO_MEMORIA.json>) registra **447 testes
em 23,890 s, `OK (skipped=1)`**, sem falhas ou erros; o skip é o caso de symlink sem
privilégio Windows (`WinError 1314`). Sintaxe de 75 fontes e `pip check` aprovados;
26,785 s no roteiro completo. Hashes antes/depois das 75 fontes iguais. O roteiro
[validate_memory_revision.py](<tools/validate_memory_revision.py>) salva logs próprios
por execução e preserva o relatório anterior, inclusive a falha diagnosticada.
A execução é direta na `.venv`, não uma nova medição das cotas do supervisor Windows.

[VALIDACAO_MEMORIA_UI.json](<archive/cleanup_2026_11_13/history/VALIDACAO_MEMORIA_UI.json>) registra **26 testes aprovados**,
11,104 s no roteiro, nove layouts em 800×560 (três abas × escalas Tk 100/125/150%), CRUD,
revisão, persistência e fechamento/reabertura com worker de gravação em andamento.
Nenhum erro não propagável, `RuntimeWarning` ou acesso Tk fora da thread dona foi
observado. Tema `clam` e estilos genéricos preservados. O ensaio usa bancos temporários,
não o App completo, screenshots ou DPI real do Windows. Seus três hashes são coletados
após o ensaio; a igualdade antes/depois de 75 fontes é evidência do roteiro separado.

A suíte completa inicialmente expôs regressões que os ensaios isolados não revelavam:

- Defaults globais indevidos selecionavam a API nativa para clientes compatíveis.
  Restaurados `native_api=False`, `keep_alive=2m` e `num_ctx=4096` no provider genérico;
  o App configura explicitamente API nativa e `24h` somente na sessão autônoma local.
- Traces de `StringVar` e callbacks retinham ciclos Tk após destruir os widgets.
  A limpeza agora remove os traces e libera variáveis na thread dona; workers não
  transportam callbacks GUI ou tracebacks. A regressão comprova a finalização de
  11 variáveis na thread dona antes de um GC deliberado no worker. Não se desabilitou
  GC, suprimiu finalizadores nem ampliou o timeout para esconder o problema.
- Uma gravação Windows de mesmo tamanho manteve `mtime_ns` idêntico entre as leituras.
  [input_manifest.py](<input_manifest.py>) agora confere uma segunda leitura limitada
  do mesmo handle, além da identidade/metadados/hash. A regressão cobre timestamps
  restaurados; não há promessa de eliminar todo TOCTOU ou escritor hostil mutate/revert.

Contratos cobertos incluem contexto da sessão atual desde o primeiro turno/restart,
inbox autônoma separada do Gemini, evidência literal, autoaprovação atômica/deduplicação,
recibos de estado atual versus histórico, eventos e resumo de métricas por commit real.
Isso **não comprova qualidade ou latência do modelo real**. Não houve nesta revisão
inferência real, Gemini, web pública nem hardware de áudio. A consolidação legada foi
suspensa em vez de executar alterações não atômicas em schema incompatível.

O [guia prático](<GUIA_MEMORIA.md>) descreve cadastro manual, aprendizagem pelas rotas,
revisão, IDs dos recibos e limites de privacidade.

### 4.2. Incremento anterior — relatórios preservados, não retestes atuais

| Execução histórica | Resultado observado e limite |
| --- | --- |
| Suíte histórica do incremento anterior | **388 testes em 23,344 s, `OK (skipped=1)`**; skip por falta de privilégio Windows para criar symlink. Receita de testes real sobre snapshot aprovado; mocks/componentes explicitamente reais não validam Gemini/hardware ou latência de modelo. A medição intermediária de 368 testes/31,252 s é anterior, não final. |
| Dependências | `pip check` atual passou; isso verifica dependências declaradas, não desempenho ou funcionamento externo. |
| [VALIDACAO_PROJETO_JOBS.json](<archive/cleanup_2026_11_13/history/VALIDACAO_PROJETO_JOBS.json>) | PASS, 33,317 s: duas receitas fixas reais, sequenciais, uma tentativa cada, sem retry, em snapshots de 64 fontes Python/1.123.317 bytes. Testes: Job de 27,019 s incluindo preparação, com tempo unittest de 23,344 s. Compilação: 1,782 s, `exitcode=0`, log vazio, 1.852.838 bytes gerados observados; verifica sintaxe/bytecode, não imports ou comportamento. |
| Recibos finais do SO/integridade | Ambos os Jobs: memória 2.147.483.648 bytes, CPU flags 5/rate 2500 (25% hard-cap), prioridade 16384 (abaixo do normal), flags 8736 e `KILL_ON_JOB_CLOSE=true`, consultados no kernel. Fontes originais antes/depois e snapshots mantiveram tamanhos/hashes; Jobs terminais, supervisor parado, temporários removidos. Logs/artefatos dentro dos limites monitorados, não quotas de disco ou benchmark de pressão. |
| [VALIDACAO_TAREFAS.json](<archive/cleanup_2026_11_13/history/VALIDACAO_TAREFAS.json>) anterior | PASS em 4,225 s; 6 verificações, 5 Jobs reais: análise sem alterar entradas, ambiente reduzido, isolamento de imports do alvo, compilação e cancelamento da árvore. Cancelamento dos 3 processos conhecidos teve ack em cerca de 0,007 s. |
| Escopo anterior de compilação/PDF | No relatório anterior, compilou 3 fixtures sintéticas/3 bytecodes, e só manifestou/hashou 63 fontes do checkout; não confundir com a execução final das 64 fontes acima. A falha esperada de PDF indisponível/incompleto verifica isolamento de import, não suporte aprovado a qualquer PDF. |
| [VALIDACAO_CINEMATICA.json](<archive/cleanup_2026_11_13/history/VALIDACAO_CINEMATICA.json>) | PARTIAL geral. Layout/lifecycle automatizados passaram em 40,136 s: App/Tk real, SQLite sintético, três modos × escalas Tk 100/125/150%, nove cenários sem falha geométrica medida, chamada Tk fora da thread ou callback Tcl residual; uma root, identidade e Escape/geometria preservados. A revisão dos PNGs a 100% encontrou marca/subtítulo ausentes na Central e orb/hero ausente no Painel, embora as métricas de widgets passassem. Causa não comprovada; isso impede aprovação visual total. Falhas anteriores continuam históricas. Não é DPI real do Windows, modelo ou dispositivo. |
| [VALIDACAO_WEB_PUBLICA.json](<archive/cleanup_2026_11_13/history/VALIDACAO_WEB_PUBLICA.json>) | PARTIAL: 1/4 probes passou, leitura de `docs.python.org/robots.txt` com hash e 916 caracteres serializados. A primeira URL falhou (`fetch_failed`); duas buscas DuckDuckGo falharam (`http_error`, resposta não 200; código específico não comprovado). Zero buscas bem-sucedidas. Quatro saltos reservados consumiram o consentimento total, sem retry; a continuação levou 31,532 s. |
| [VALIDACAO_IPHONE.json](<archive/cleanup_2026_11_13/history/VALIDACAO_IPHONE.json>) | PARTIAL, 1,865 s: Windows 10 build 19045, pacote 1.25072.81.0 instalado e driver BLE presente. Pareamento, chamadas, mensagens e notificações `NOT_TESTED`; sem abrir app, dados privados ou rede. |
| Modelo/evolução naquela rodada | INCONCLUSIVE: nove probes puros passaram, mas o job gerenciado perdeu seu resultado, sem novo JSON de execução de modelo. Não há novo PASS do modelo nem retry; o relatório anterior permanece histórico e não valida automaticamente esse dispatcher. |
| [VALIDACAO_GUI.json](<archive/cleanup_2026_11_13/history/VALIDACAO_GUI.json>) anterior | FAILED em 142,269 s: Ollama/Whisper reais iniciaram em 21,713 s, mas o primeiro envio terminou em `ReadTimeout` no limite HTTP de 120 s, sem resposta. Segundo envio não testado. Transições ociosas de modo preservaram nove identidades/conteúdo e quatro probes sintéticos de política passaram. Cleanup fechou App/worker/supervisor, sem callbacks Tk residuais; 17 fontes listadas estáveis. Uma exceção de callback foi a asserção do validador diante do timeout, não novo erro Tcl de layout. Uma tentativa, sem retry/aumento dos limites. |

O manifesto das receitas finais tem SHA-256
`a79cf88c07d38250339c908c7a5cc418e39e743356eb5841e42ea8015793558f`, com entradas,
logs e recibos preservados. Fontes congeladas e modelos ociosos foram pré-condições
declaradas pelo operador; o helper não prova bloqueio global contra concorrência.

Os hashes identificam o snapshot medido e não garantem identidade após alterações
posteriores. O ensaio cinematográfico pertence às fontes registradas naquela execução;
as alterações posteriores não são um novo teste visual ou de modelo.

A suíte final cobre contratos com serviços/áudio/ações simulados, salvo testes explícitos
com componentes reais como o decoder PyAV. Um teste unitário não é uma chamada Gemini,
acesso web real ou exercício de hardware. Skip, falhas e escopo continuam registrados,
sem compensar resultados negativos com o número de testes que passou.

## 5. Evidências históricas — não reclassificar como atuais

### Áudio sintético do reparo

[VALIDACAO_LOCAL.json](<archive/cleanup_2026_11_13/history/VALIDACAO_LOCAL.json>) registra texto e STT/TTS reais com Ollama
`qwen2.5:7b`, Whisper `base` CPU/int8 e Piper `pt_BR-faber-medium`:

- Dois turnos de texto na mesma sessão, callbacks e síntese.
- WAV sintético "Quanto é dois mais dois?" transcrito "Quanto é 2 mais 2?" e resposta
  "É 4.", com três saídas WAV não vazias, mono, 22.050 Hz.
- Inicialização 9,047 s; texto 6,605 s e 3,772 s; áudio sintético 5,111 s;
  total **24,923 s**.

Esse cenário de [validate_local.py](<tools/validate_local.py>) **não foi repetido no
perfil atual** e não comprova microfone/alto-falante. O modo offline do Hugging Face e
os eventos de socket/DNS auditados no Python não bloqueiam necessariamente ConnectEx
nativo do Windows e não monitoram o serviço Ollama separado. Não é isolamento de rede.

### Memória/arquivo e GUI do incremento anterior

O incremento anterior concluiu **231 testes em 12,236 s**, `pip check` e compilação OK.
São evidências históricas, não a suíte final deste incremento.

| Histórico | Medição e alcance |
| --- | --- |
| [VALIDACAO_EVOLUCAO.json](<archive/cleanup_2026_11_13/history/VALIDACAO_EVOLUCAO.json>) | PASS de 210,778 s: inicialização 19,934 s; proposta/resposta 124,828 s; memória 23,612 s; arquivo 33,952 s. Dados sintéticos, aprovação simulada, novas bases/conversa e recuperação de `7429`/`AUR-5291`; sem áudio, web, Windows ou Gemini. |
| [VALIDACAO_GUI.json](<archive/cleanup_2026_11_13/history/VALIDACAO_GUI.json>) | PASS de 122,521 s: inicialização 15,171 s; turnos 83,463 s e 23,722 s; parada 0,066 s. App/Tk oculto, modelos reais, duas respostas, worker parado e seletor desbloqueado, sem chamada cloud. |

Os roteiros históricos [validate_evolution.py](<tools/validate_evolution.py>) e
[validate_gui.py](<tools/validate_gui.py>) não foram executados nesta revisão. Precisam
ser adaptados antes de um novo benchmark: o primeiro ainda chama o compositor sem o
assistente atual; o segundo verifica limites do perfil anterior. O teste de evolução
usa callbacks próprios, não todo o dispatcher do App. O teste GUI desativa áudio físico,
ações, bandeja/hotkeys/wake word. O JSON GUI antigo foi preservado do stdout com
proveniência; o roteiro passou a salvar o JSON automaticamente. Isso não transforma
um histórico em aprovação atual, nem comprova latência constante, ganho multiplicativo
ou voz local fluida.

### Reproduzir sem confundir os cenários

Feche a conversa e execute uma verificação por vez. Estes comandos opcionais exercitam
contratos e a janela de memória com bancos temporários, sem inferência real:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -B tools\validate_memory_ui.py
```

A suíte e o validador de memória contêm Tk real: não os execute em paralelo. O validador
salva seu próprio relatório; não sobrescreve as evidências históricas de modelo.
Um benchmark futuro exige adaptar os dois roteiros antigos descritos acima, congelar
fontes/configuração e salvar nova evidência, sem sessão concorrente.
Os testes de web pública e diagnóstico Phone Link exigem consentimento explícito nos
respectivos roteiros; a existência deles não significa que funções externas passaram.

## 6. Referências e licenças

| Referência fornecida | Contribuição adotada como conceito | O que não foi incorporado como promessa |
| --- | --- | --- |
| [Guia Matheus Tilli](<C:/Users/Usuario/Downloads/jarvis-guia-de-instalacao-matheus-tilli.pdf>), pp. 2–5 | Ferramentas reais, começar somente leitura e confirmação em código. | Não equivale a assistente Windows autônomo totalmente offline; usa Claude Code/ElevenLabs. |
| [Prompt Pack local](<C:/Users/Usuario/Downloads/Run-Jarvis-Fully-Local-Prompt-Pack.pdf>), pp. 8–16 | Validação ponta a ponta, latência e recuperação em outra sessão. | Briefings/prompts não são código pronto; recomendações Apple/MLX não foram instaladas neste Windows. |
| [fullstack-agent](<archive/cleanup_2026_11_13/references/fullstack-agent/fullstack-agent-main/README.md>) | Separar memória/voz/ações e preservar dados existentes. | O ZIP contém instalador/documentação, não todos os quatro repositórios; não foi instalado sobre este projeto. |
| [Mark-LVI](<archive/cleanup_2026_11_13/references/Mark-LVI/Mark-LVI-main/readme.md>) | Contratos de providers, limites, confirmação e resultados explícitos adaptados ao pipeline. | Descobrir um provider não valida disponibilidade, desempenho ou segurança. |

Jev/TypeSafe inspira apenas **decisões tipadas, snapshots, validação e abstenção**,
conforme as referências [models](<https://docs.typesafe.ai/models.md>) e
[model jaggedness](<https://docs.typesafe.ai/model-jaggedness.md>). Não foi integrado
SDK/API TypeSafe, selecionada chave, clonado produto ou criado novo chat/executor remoto.
O supervisor não usa agentes Codex/Claude. Não foram executados os instaladores das
referências para substituir o projeto do usuário.

fullstack-agent indica AGPL-3.0-or-later; Mark-LVI indica CC BY-NC 4.0 em sua
[licença](<archive/cleanup_2026_11_13/references/Mark-LVI/Mark-LVI-main/LICENSE>). Adaptações anteriores não têm licença
regularizada automaticamente por este texto. Audite as obrigações antes de redistribuir
ou usar comercialmente; a auditoria não é parecer jurídico.

## 7. Limites que continuam valendo

- Seleção local/Econômico/Live manual, sem fallback automático ou transporte de histórico.
- Gemini REST/Live cobertos por contratos/testes simulados, sem validação cloud real.
- Recuperação local lexical e limitada; sem memória vetorial/embeddings ou Oracle automático.
- O pipeline local não oferece visão integrada, clique por coordenada, streaming token
  a token na GUI ou interrupção da resposta por fala.
- Modelos locais exigem instalação. Registros de LM Studio/Vosk/Kokoro/ElevenLabs/Edge
  não comprovam funcionamento; a configuração GUI exercitada usa Ollama/Whisper/Piper.
- Perfil de 4 threads/contexto 4.096/256 tokens por geração reduz trabalho, mas não limita
  rígida ou globalmente a RAM/CPU do Ollama. Só os subprocessos do supervisor têm os
  hard caps de Job descritos; disco é monitorado, não uma quota de SO.
- **Sem treinamento, autoedição, instalação autônoma, tarefas diárias de pesquisa ou
  promoção automática de fonte web à memória.**
- **Modo autônomo somente local:** o E2E antigo não confirmou persistência do aprendizado.
  A revisão atual separa as inboxes, corrige contexto/recibos e testa persistência em
  bancos sintéticos; isso não é prova de qualidade/latência do modelo real. Retenção
  `24h` solicita uso de RAM, não início instantâneo. Consolidação suspensa por schema
  incompatível/atomicidade; existem métricas de metadados, mas não roteador híbrido.
  O fallback Gemini de pesquisa permanece placeholder, não integração funcional.**
- Bancos/backups não criptografados; esquecimento lógico não é expurgo físico de cópias.
- Confirmação, snapshots, quotas, manifesto e checkpoints não provam imunidade a prompt
  injection, isolamento de rede/filesystem ou reversão de efeitos já iniciados.
- iPhone: somente orientação, abertura da UI e diagnóstico parcial; nenhuma função
  privada ou comunicação do aparelho foi validada.

Esses limites fazem parte da entrega. Validação parcial, falha ou inconclusiva não vira
aprovação por expectativa nem pelo PASS de outro cenário; uma avaliação posterior exige
medidas próprias com escopo explícito.