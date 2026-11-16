# Jarvis — política comum, memória revisável, ferramentas locais e modo autônomo experimental

## Escopo desta entrega

O Jarvis mantém as três rotas **Pipeline local**, **Econômico** e **Natural ao vivo —
Gemini Live**, selecionadas manualmente. Este incremento acrescenta uma política de
ferramentas compartilhada, aprendizado revisável nas três rotas, perfil de apresentação,
interface cinematográfica, análise estática autorizada, tarefas locais supervisionadas e
um painel de orientação do Vincular ao Celular. **Adiciona modo autônomo experimental
(sem mudar a versão global 0.15.2):** auto-aprovação de aprendizados seguros com evidência literal rastreável,
pesquisa web com cotas expandidas e modelo aquecido (keep_alive=24h). Não é treinamento
de pesos, autonomia ilimitada, roteador automático local/cloud ou integração de
mensagens do iPhone.

**Revisão atual de memória/frontend:** 447 testes em 23,890 s, `OK (skipped=1)`,
sintaxe de 75 fontes e `pip check` aprovados; 26 testes da janela e nove layouts
aprovados. Não foi um benchmark de modelo real. Consulte a seção 8 e o
[guia prático de memória](<GUIA_MEMORIA.md>).

**Evidência histórica anterior à revisão de memória:** a suíte teve **388 testes em 23,344 s, `OK` com 1 skip**,
a compilação das 64 fontes selecionadas e `pip check` passaram. As duas receitas reais
foram executadas sequencialmente em Jobs limitados, sem retry. Isso não valida todos os
serviços e dispositivos: a tentativa de evolução anterior é inconclusiva, a GUI falhou
por timeout e a validação visual e web é parcial. **Validação do modo autônomo:
histórica PARCIAL** (2/3 turnos, web search timeout, learning não confirmado no banco).
Não repetida nesta revisão. Veja
[VALIDACAO_AUTONOMO.json](<archive/cleanup_2026_11_13/history/VALIDACAO_AUTONOMO.json>). Resultados atuais e históricos
são separados na seção 8, sem um PASS global.
A [auditoria](<AUDITORIA_JARVIS.md>) preserva a causa e a correção do problema de áudio
anterior.

## 1. Iniciar, escolher uma rota e personalizar

1. Feche a instância antiga e execute [2_INICIAR.bat](<2_INICIAR.bat>). O iniciador usa
   o Python da `.venv` do projeto, não o Python global.
2. Com a sessão parada, escolha a rota e ajuste as permissões em **SISTEMA**. Comece
   com visão, controle de aplicativos e pesquisa web desligados se não precisar deles.
3. Para uso local, escolha **Pipeline local — STT→LLM→TTS (offline)** e aguarde a
   inicialização. A leitura das respostas pode ficar desligada para começar por texto.
4. Pare a sessão antes de trocar de rota. Não há fallback automático nem transferência
   automática de histórico entre local e Gemini. Selecionar Gemini não comprova acesso
   ao serviço; sua utilização depende da configuração e pode enviar dados à nuvem.

O perfil explícito da GUI local usa Ollama `qwen2.5:7b`, Whisper `base` CPU/int8 e,
quando a leitura está ligada, Piper `pt_BR-faber-medium`. Os modelos precisam estar
instalados; um download inicial não é operação offline. A recuperação local de memória
não chama Gemini. Os limites de modelo abaixo são configurações e orçamentos, **não**
um teto de CPU/RAM do serviço Ollama.

### Personalidade

Com a sessão parada, selecione **CENTRAL → Perfil**, ajuste nome, idioma, tom,
detalhe, diretrizes e finalidade e salve. São seis campos de texto, até 2.500 caracteres no
conjunto, com limites individuais. **Restaurar padrão** requer confirmação.

O perfil é persistido localmente e composto nas três rotas por
[personality.py](<personality.py>). Não altera modelo, ferramentas, permissões,
confirmações ou regras superiores; não deve conter credenciais. Arquivo inválido gera
aviso e perfil padrão temporário: salvar não sobrescreve silenciosamente o original
corrompido. Só a restauração explícita pode substituí-lo. Isso é personalização de
apresentação, não treinamento nem uma fronteira de segurança contra prompt injection.

### Central cinematográfica

Os controles **Central**, **Painel** e **Compacto** reorganizam a mesma aplicação e
preservam a mesma sessão/chat; não abrem um segundo assistente. Escape retorna do modo
central e restaura a geometria do painel. Há opção de reduzir movimento.

O mapa de memória de [cinematic_ui.py](<cinematic_ui.py>) oferece pesquisa literal,
filtros de tipo/origem, paginação e detalhes. Exibe até 150 registros e 150 associações
registro→grupo por página, sobre um snapshot limitado a 10.000 memórias e 100 propostas.
As linhas representam agrupamento **derivado do tipo ou da origem literal**, não
relações semânticas inferidas; uma memória `sql_relacao` continua sendo um registro,
não uma aresta entre conceitos inventada pelo desenho. Detalhes/histórico consultam os
dados reais sob demanda. Leituras assíncronas continuam possíveis durante uma sessão;
controles de alteração/revisão ficam bloqueados enquanto o assistente está ocupado.

A atualização usa uma cadeia de timer: até 20 quadros/s em atividade, mais lenta quando
ociosa, oculta ou com movimento reduzido. Isso limita animação, não garante uma taxa de
CPU. A verificação de layout com `tk scaling` não equivale a testar configurações reais
de DPI do Windows em todos os monitores.

## 2. Memória e aprendizado: proposta não é aprovação

Com **Memória personalizada e técnica entre sessões** habilitada, o pipeline local
recupera memórias ativas e trechos do índice autorizado novamente a cada turno textual
ou transcrito. Não injeta o banco inteiro nem varre o disco a cada fala. O índice de
arquivos é configurado em **SISTEMA → Pastas e arquivos autorizados**; alterações nos
arquivos exigem nova indexação. A recuperação é lexical, sem embeddings, OCR ou conexão
automática ao Oracle.

Exemplo de ensino por texto:

> Prefiro respostas objetivas e curtas. Proponha essa preferência como aprendizado,
> usando a primeira frase como evidência literal.

1. No modo normal, a sugestão aparece como **pendente**, sem alterar a memória ativa.
   No autônomo local, tipos seguros podem ficar ativos; confira o recibo e o Histórico.
2. Pare a sessão e abra **MEMÓRIA → Pendentes**.
3. Confira tipo, título, conteúdo, citação literal, origem, sessão/turno e campos de
   lembrete/rotina, além do registro anterior que será substituído.
4. Use **Aprovar e ativar…** ou **Rejeitar…** e confirme. Esta revisão é uma decisão humana explícita.
5. Uma sessão posterior pode recuperar a memória aprovada. O editor de memória continua
   disponível para cadastro manual, edição e esquecimento autorizados.

### Contrato nas três rotas

[learning.py](<learning.py>) e [session_policy.py](<session_policy.py>) atendem os nove
tipos: `preferencia`, `projeto`, `lembrete`, `rotina`, `aprendizado`, `sql_tabela`,
`sql_relacao`, `sql_consulta` e `sql_regra`. Chamadas legadas de cadastro feitas pelo
modelo também passam pelo serviço de aprendizado. Local normal e Gemini deixam
propostas pendentes; a inbox separada do local autônomo pode autoaprovar tipos seguros.
Lembretes e rotinas não se tornam ativos sem revisão humana.

- A evidência, após retirar apenas espaços das pontas, deve ser uma **substring literal
  de 8–500 caracteres da entrada confiável do usuário no turno atual**. Não vale
  corrigir maiúsculas, normalizar espaços internos ou usar resumo/paráfrase do modelo.
- Local: usa o texto digitado ou a transcrição de entrada do STT daquele turno.
- Econômico: usa texto digitado. Na GUI, aprendizado fica desabilitado para pedidos com
  áudio, inclusive áudio acompanhado de texto; o resumo de áudio produzido pelo modelo
  não é uma fonte confiável para criar a evidência.
- Live: usa somente a transcrição **de entrada** recebida do serviço no turno atual,
  nunca a transcrição da resposta. Sem transcrição disponível no momento da chamada,
  a proposta é recusada; transcrição tardia não dispara replay automático.
- Origem `local`, `economic` ou `live`, sessão e turno são registrados. Ao concluir ou
  interromper o turno Live, a proveniência transitória, cotas e deduplicação são renovadas.
  Cada tarefa já preparada conserva sua própria entrada/contexto e evento de cancelamento;
  conclusão normal não os troca pelo texto do turno seguinte. O receptor continua ativo
  durante confirmações; interrupção/parada cancela tarefas nos checkpoints cooperativos.
  Na reconexão, tarefas/contexto anteriores são retirados antes do novo turno. Oito lotes
  de ferramentas podem aguardar; ultrapassar esse teto encerra a sessão, sem fila ilimitada.
- São permitidas até duas tentativas de proposta por turno e 500 propostas pendentes.
  O histórico técnico retém até 200 propostas finalizadas e 200 revisões recentes.
- Título: até 120 caracteres; conteúdo: até 1.000, ou 4.000 para os tipos SQL.
  Lembretes/rotinas têm validação adicional de data, gatilho, horário e aplicativo.
  Uma proposta de rotina não executa a rotina antes da aprovação.

A citação comprova a origem textual, **não a verdade da interpretação**. Fontes web,
hipóteses, saída de ferramentas e segredos não autorizam aprendizado. Filtros de
credenciais são defensivos, não uma garantia de detectar toda informação sensível.
A aprovação atualiza memória, revisão e status da proposta numa única transação SQLite;
isso não transforma todo o lote de ferramentas em uma transação reversível.

### Migração e esquecimento

A migração de um banco legado faz antes uma cópia consistente pela API de backup do
SQLite, incluindo WAL confirmado, com nome único e sem sobrescrever uma cópia anterior.
Falha de backup aborta a migração. Os bancos e backups são locais e **não criptografados**.

Esquecer remove logicamente a memória e propostas/revisões associadas identificadas pela
aplicação. Não promete apagar fisicamente páginas livres, WAL, backups, cópias do Windows
ou dados já enviados a um serviço cloud. Gerencie essas cópias privadas separadamente.
A migração preserva registros antigos; não inventa evidência ou aprovação retroativa.
Não há treinamento de pesos, autoedição do código ou pesquisa diária autônoma.

## 2A. Modo autônomo local e a revisão de memória

**SISTEMA → MODO AUTÔNOMO** só é aplicado ao iniciar o pipeline local. O serviço de
revisão da janela e as rotas Econômico/Live conservam a política normal; o checkbox
não muda uma conversa que já esteja em andamento.

A revisão usa [system_prompts.py](<system_prompts.py>) para explicar somente as
capacidades da rota. O prompt local recebe a lista real de ferramentas e diferencia
memória ativa, pendência, histórico e arquivo indexado. Não exige uma consulta extra
antes de toda resposta e não anuncia ferramentas que aquela sessão não tem.
[GUIA_MEMORIA.md](<GUIA_MEMORIA.md>) contém exemplos de ensino, correção e cadastro manual.

A inbox local autônoma pode aprovar `preferencia`, `projeto`, `aprendizado`, `sql_tabela`,
`sql_relacao`, `sql_consulta` e `sql_regra`. A evidência precisa ser literal da entrada
atual confiável (texto ou transcrição STT local), com 8–500 caracteres. Conteúdo,
proposta e revisão são gravados numa transação, com sessão/turno e conteúdo/origem
anteriores na correção. `lembrete` e `rotina` continuam pendentes. Web, hipótese,
saída do modelo e segredo nunca servem como evidência. Autoaprovação não comprova que
a interpretação do modelo está correta.

O recibo separa:

| Campo/estado | Significado |
| --- | --- |
| `status=approved`, `memory_active=true` | Esta chamada aprovou conteúdo ativo. |
| `status=pending` | Esta chamada criou proposta para revisão; não ativou memória. |
| `status=unchanged` | Não fez nova alteração. Pode existir proposta antiga pendente, rejeitada ou aprovada; confira os demais campos. |
| `proposal_id`, `memory_id` | IDs distintos: proposta não é memória. O `id` legado é o ID da proposta. |
| `proposal_status` | Estado histórico da proposta, não uma afirmação de atividade atual. |
| `memory_active` | Se o conteúdo equivalente é de fato a memória ativa atual. |
| `ok=false` | Não confirme salvamento; explique a falha. |

A deduplicação preserva a evidência original e não inventa revisão para item já
cadastrado manualmente. Ligar o autônomo não autoaprova pendências antigas nem
reativa conteúdo rejeitado ou substituído. Novas aprovações e pendências têm eventos
separados na GUI; duplicatas não inflam os contadores.

### Pesquisa e anti-loop

O autônomo dispensa diálogo por consulta pública, mas mantém cotas 5/50/200 saltos
HTTP por turno/sessão/dia UTC e validações HTTPS/DNS/TLS. O modo normal segue 2/12/24 e
pede autorização. Não é navegação irrestrita, acesso a login ou execução de scripts.
O fallback Gemini de busca do módulo é um placeholder, não grounding cloud funcional.
Não há roteador automático local↔Gemini.

O contexto do assistente atual é ligado **antes** de iniciar a sessão e renovado uma
vez por entrada, não por lote de ferramentas. `LoopGuardian` conta inclusive entradas
sem ferramentas, recusa três entradas iguais consecutivas, limita 50 turnos por sessão
e três chamadas por nome de ferramenta no turno. O circuit breaker abre após erros
consecutivos; o motor também deduplica chamadas e limita rodadas. Esses controles não
são prova de ausência de todo loop; não há pesquisas/autoedição contínuas em background.

O LLM continua `qwen2.5:7b`, contexto 4096, quatro threads CPU e até 256 tokens por
geração. A retenção solicitada é `24h` no autônomo e `2m` no normal; parar tenta
liberá-lo. Retenção usa RAM e não garante zero recarga, menor custo elétrico ou ganho
de inteligência. O prazo de 300 s não é meta de latência nem correção automática do
`ReadTimeout` histórico.

### Consolidação e métricas: alcance real

A consolidação diária/atalho de escrita está **suspensa**: o módulo experimental
usava campos de histórico incompatíveis e podia produzir alterações parciais. Não
execute a CLI no banco real esperando garantia de migração ou recuperação. O timer
das 03:00 não é mais iniciado pela aplicação.

O dispatch autônomo registra `tool_call` e `loop_guardian_block` como metadados JSONL
no diretório de dados local. Não usa os helpers antigos que gravavam prompt/evidência,
consulta ou argumentos; logs antigos devem ser tratados como privados. Sessão, turno,
nome, resultado resumido e latência permitem diagnóstico, não explicam o raciocínio
interno do modelo. A tela lê o resumo usando o diretório e a data corretos e mostra
limites/omissões. O banco de aprendizado conserva conteúdo/evidência por necessidade
de auditoria. Persistência/cache auxiliares existentes não equivalem a retomada
transacional automática do estado da GUI após reboot.

## 3. Bancada de análise estática

Selecione **CENTRAL → Analisar**, escolha `code`, `document`, `interface`, `binary` ou `protocol`, informe
o objetivo e selecione arquivos que você tem direito de analisar. Confira a lista e o
SHA-256 do manifesto na confirmação. JSON/HAR exigem a autorização adicional da caixa
específica. Não selecione credenciais ou conteúdo privado que não queira processar.

O fluxo de [app_panels.py](<app_panels.py>) cria um manifesto explícito e uma cópia
validada das entradas; não fornece um shell ao modelo. O analisador
[analysis_workbench.py](<analysis_workbench.py>) opera estaticamente:

| Entrada | O que o relatório pode afirmar | O que não faz |
| --- | --- | --- |
| Python/código textual | Símbolos, imports e chamadas sintáticas via AST Python; pistas lexicais em outros textos. | Não resolve grafo dinâmico de chamadas, não executa/importa o alvo e não prova equivalência funcional. |
| Documentos | Texto limitado de formatos admitidos; DOCX pelo XML do corpo; PDF textual depende de parser confiável disponível. | Não faz OCR nem garante extração de todo elemento visual ou anexo. |
| HTML/CSS | Estrutura e referências estáticas selecionadas. | Não executa JavaScript, renderiza navegador ou reproduz o layout visual. |
| PE32/PE32+ | Cabeçalhos, seções, imports/exports e strings com offsets, quando reconhecidos. | Não executa, desassembla, contorna proteção ou recupera algoritmos proprietários; ELF/Mach-O são identificados como não suportados. |
| HAR/JSON/especificação | Metadados selecionados, pistas e redação de campos sensíveis. | Não captura tráfego, usa hooks, repete requisições nem preserva indiscriminadamente cookies, valores de query e corpos. |

Evidência inclui arquivo, linha ou offset e SHA-256 quando aplicável. Inferências,
limitações e próximos passos são campos separados: uma hipótese não deve aparecer como
fato observado. O texto de objetivo não torna o processo um agente capaz de executar
pedidos arbitrários.

[input_manifest.py](<input_manifest.py>) limita a seleção a 500 arquivos/50 MB no total,
com orçamentos cumulativos menores para texto (8 MB) e binários (32 MB). Recusa travessia,
links simbólicos/hardlinks e pontos de reanálise conhecidos, diretórios de dependências
ou controle de versão, nomes sensíveis e JSON não autorizado. A leitura revalida
identidade/tamanho/hash antes de copiar. São precauções contra troca de entrada e leitura
acidental, **não uma sandbox de filesystem nem prova contra qualquer escritor hostil**.

Há ainda limites de trabalho: 200 mil caracteres de texto, 25 mil nós AST, 5 mil itens
de evidência e relatório de até 20 MB. O subprocesso de análise usa `python -I` com o
script confiável por caminho absoluto; módulos existentes nas entradas não devem
substituir os imports do analisador. O alvo não é executado.

### URL pública informada pelo usuário

No mesmo painel, **Ler URL pública (confirmar)** aceita uma URL explicitamente informada
e confirmada por você, sem necessidade de uma busca prévia. Usa a barreira HTTPS e as
cotas de [web_research.py](<web_research.py>), retorna somente trecho textual e não envia
os arquivos selecionados. Não é captura visual, clone de site, navegador autenticado ou
ferramenta de URL arbitrária entregue ao modelo.

## 4. Tarefas headless: recursos limitados, não isolamento de segurança

Selecione **CENTRAL → Tarefas** com a conversa parada. Há receitas fixas de **Testes do Jarvis** e
**Compilar fontes**, sobre cópia dos arquivos próprios selecionados de raiz, testes e
providers, mais o helper explícito [validate_cinematic.py](<tools/validate_cinematic.py>)
que os testes de layout importam. Isso não inclui todos os validadores de modelo em
`tools/`. Leia a confirmação de confiança e o manifesto. Não aprove testes se o projeto
contiver código não revisado: testes Python **executam código**; `compileall` compila sem
importar os módulos do alvo. Nenhum pacote é instalado automaticamente.

[job_supervisor.py](<job_supervisor.py>) aceita uma tarefa ativa e até quatro em espera,
sem shell livre, comandos do modelo ou agentes Codex/Claude. Em Windows, o processo nasce
suspenso, recebe os limites de Job Object e só depois é retomado. Falha de confinamento
não autoriza fallback sem os limites.

| Receita da GUI | Tempo máximo | Memória do Job | CPU do Job |
| --- | ---: | ---: | ---: |
| Testes | 300 s | 2.048 MiB | 25% hard cap |
| Compilação | 600 s | 2.048 MiB | 25% hard cap |
| Análise estática | 60 s | 512 MiB | 25% hard cap |

O Job usa prioridade abaixo do normal e encerramento da árvore ao fechar seu handle.
O ambiente filho é reduzido: não herda chaves de API, proxies ou `PYTHONPATH`, e usa
HOME/AppData/TEMP próprios. Isso **não impede** código aprovado de acessar outros arquivos
ou rede com a conta do usuário. Job Object é contenção de processos/recursos, não sandbox
de filesystem/rede ou máquina virtual. Seus limites não se aplicam ao serviço Ollama.

Logs (1 MB) e artefatos (20 MB) são monitorados; **não são cotas rígidas de disco do SO**.
O histórico é limitado a 20 tarefas, com limpeza segura de snapshots antigos quando
possível, não promessa de eliminação física de todas as cópias.

**Cancelar** encerra a árvore do Job. Antes de iniciar uma interação do assistente, a GUI
cancela as tarefas e espera confirmação de encerramento por até 2 s. Se essa confirmação
falhar, a nova inferência não começa. Isso é diferente do cancelamento cooperativo das
ferramentas/threads da conversa, que não pode matar uma thread nativa nem desfazer ações.

## 5. Pesquisa web do pipeline local

1. Pare a sessão e habilite **SISTEMA → Pesquisa web no pipeline local**. A opção volta
   desligada ao reabrir o aplicativo; não é consentimento permanente.
2. Peça uma pesquisa e confira a consulta exata antes de autorizar. A busca usa o
   endpoint HTML público do DuckDuckGo.
3. A leitura pelo modelo restringe-se a URLs retornadas pela busca da mesma sessão e
   exige nova confirmação. Negar ou deixar expirar não inicia a operação correspondente.

Memórias/arquivos não são anexados automaticamente à requisição, mas o modelo vê o
contexto local e **pode incluí-lo no texto da consulta**. Revise o payload. O buscador
recebe a consulta e os sites recebem a URL, o IP e dados normais da conexão.

Somente HTTPS público na porta 443; DNS e redirects são revalidados e a conexão fixa um
IP público validado, mantendo TLS/SNI do host. Não há cookies, proxy de ambiente,
JavaScript, login ou download/execução de arquivos. Redirect público pode ocorrer sem
nova caixa por salto e consome cota. O resolvedor `getaddrinfo` do Windows pode exceder
o prazo; ao retornar expirado/cancelado, não se inicia novo connect protegido.

| Orçamento web | Limite |
| --- | --- |
| Saltos HTTP | 2/turno, 12/sessão, 24/dia UTC; falhas e redirects contam. |
| Resposta | Corpo até 400.000 bytes; até 3 fontes por busca; resultado textual em torno de 3.000 caracteres. |
| Cache | 20 entradas por 10 minutos em RAM; cache válido não gasta novo salto. |
| Intervalos | Mínimo 1 s entre operações novas; falha: 30 s; HTTP 429: 300 s. Sem repetição automática. |
| Prazo | 15 s, com até 8 s por operação de socket dentro desse prazo; ressalva DNS acima. |

A persistência diária guarda contadores por data UTC; não é histórico permanente de
consultas/resultados. Uma busca com redirect pode esgotar os dois saltos de um turno.
Após começar pesquisa, propostas de aprendizado e ações não somente leitura ficam
bloqueadas naquele turno local; não é isolamento permanente entre turnos.

A ferramenta fornece URL, título, trecho, horário e hash **do trecho**, não da página
inteira. O modelo é instruído a citar fontes, mas URL/hash não comprovam veracidade.
O ensaio público desta rodada foi **parcial**: uma URL retornou texto/hash, mas nenhuma
das duas buscas teve sucesso. A cota autorizada de quatro saltos foi esgotada, sem retry;
não há base para anunciar a busca pública como validada com sucesso. Veja a seção 8.

## 6. Política comum e limites da conversa

A política pura de [session_policy.py](<session_policy.py>) usa snapshots imutáveis das
declarações/permissões efetivas e decisões `permitir`, `pedir_confirmacao` ou `recusar`.
Local, Live e propostas do Econômico passam por essa barreira antes dos efeitos. Ela
não chama rede, não confirma nem executa uma ferramenta.

O preflight confere **todo o lote**: allowlist, objeto JSON finito, estrutura/tamanho,
tipos, campos obrigatórios, enums e limites do subconjunto de schema suportado,
duplicações por nome+argumentos no turno, cotas e evidência das propostas. Keywords não
suportadas são recusadas; isso **não é um validador JSON Schema geral**. O orçamento e
a deduplicação são reservados antes das confirmações/callbacks.

Ações que alteram o PC e esquecimento exigem confirmação por chamada; inspeções somente
leitura podem dispensá-la. Regras específicas continuam sendo revalidadas no dispatcher.
Pré-validar um lote não garante sucesso do Windows, do banco ou da rede: **execução é
sequencial, não atômica, e efeitos anteriores não são revertidos** se outra chamada
falhar. O motor local conserva somente turnos completos no histórico; falha/cancelamento
não conserva um histórico parcial de ferramentas como se o turno tivesse concluído.

| Recurso local da GUI | Configuração/orçamento |
| --- | --- |
| Ollama | API nativa em loopback, `trust_env=False`, contexto 4.096, 4 threads, `num_gpu=0`. |
| Saída | 256 tokens por geração, incluindo gerações intermediárias; resposta até 6.000 caracteres. Não é 256 tokens somados por turno. |
| Retenção | `keep_alive=2m` normal / `24h` autônomo; tentativa de descarregar ao parar, com prazo de 5 s; sem garantia de liberação imediata pelo serviço. |
| Whisper | CPU/int8, 2 threads, 1 worker. |
| Histórico da GUI | Até 6 turnos completos/15.000 caracteres (dentro do orçamento do modelo). |
| Recuperação | Até 6 memórias/1.500 caracteres + 1.200 de arquivos; bloco efêmero até 3.000. |
| Entrada/ferramentas da GUI | Até 8.000 caracteres de entrada, 4 rodadas/12 chamadas no motor e resultado até 4.000 caracteres; a política App pode impor teto menor (8 chamadas/2 propostas). |
| Espera | HTTP do LLM e contexto + LLM + ferramentas/confirmações: até 300 s/turno. STT, entrega e TTS ficam fora desse timer. |
| Confirmação local | 60 s, incluindo espera na fila Tk; também consome o prazo do turno. |

Esses limites não são o mesmo que os hard caps dos Jobs. O hardware consultado foi
Intel i5-10310U, oito processadores lógicos, aproximadamente 23,61 GB de RAM e Intel UHD,
sem GPU dedicada identificada. O modelo 7B já apresentou respostas lentas; não foi
comprovada conversa local fluida em tempo real, barge-in ou ganho multiplicativo de
velocidade. A GUI local entrega a resposta completa, não streaming token a token.

Contexto recuperado e remoto é dado não confiável, não autorização. Checkpoints por
chamada bloqueiam novos efeitos nos pontos protegidos após cancelamento/expiração;
não matam workers nativos, eliminam toda corrida ou desfazem um comando já iniciado.
Os validadores Python não monitoram necessariamente ConnectEx nativo nem o serviço
Ollama separado. Nenhuma dessas medidas prova isolamento total de rede ou imunidade a
prompt injection. Proteja a conta, disco, bancos e cópias do Windows.

## 7. iPhone: orientação e diagnóstico, não acesso a mensagens

Em **CENTRAL → iPhone**, **Detectar requisitos (sem parear)** consulta instalação/versão
do Vincular ao Celular e presença agregada de driver BLE. **Abrir Vincular ao Celular**
abre o aplicativo do Windows; pareamento e permissões são realizados por você nele.

A [orientação oficial da Microsoft](<https://support.microsoft.com/en-us/windows/apps/phonelink/phone-link-requirements-and-setup>)
informa Windows 10 (maio/2019+) ou Windows 11, iOS 16+ e Bluetooth Low Energy; confirme
compatibilidade, região e requisitos atuais. A detecção de driver não valida adaptador,
iPhone, chamadas, mensagens ou notificações. Notificações podem revelar códigos privados;
não pareie um computador compartilhado sem compreender o risco.

[VALIDACAO_IPHONE.json](<archive/cleanup_2026_11_13/history/VALIDACAO_IPHONE.json>) é **parcial**: Windows 10 build 19045,
aplicativo 1.25072.81.0 instalado e driver BLE presente. Pareamento, chamadas, mensagens
e notificações permanecem `NOT_TESTED`. O teste não abriu o aplicativo, pareou aparelho,
acessou dados privados ou usou rede. O Jarvis não oferece API privada do Phone Link nem
leitura/envio direto de mensagens ou integração funcional de telefonia.

## 8. Evidências e estado de validação

### Revisão atual de memória/frontend

- [VALIDACAO_REVISAO_MEMORIA.json](<archive/cleanup_2026_11_13/history/VALIDACAO_REVISAO_MEMORIA.json>): **447 testes em
  23,890 s, `OK (skipped=1)`**, sem falhas/erros. Skip por privilégio Windows de symlink.
  Sintaxe de 75 fontes e `pip check` aprovados; 26,785 s no roteiro completo e hashes
  antes/depois inalterados. Execução direta na `.venv`, não novo benchmark de Job Objects.
- [VALIDACAO_MEMORIA_UI.json](<archive/cleanup_2026_11_13/history/VALIDACAO_MEMORIA_UI.json>): **26 testes aprovados**,
  11,104 s no roteiro. Operações reais em SQLite temporário, revisão e nove layouts,
  tema/estilos preservados, nenhum erro não propagável, `RuntimeWarning` ou Tk fora da
  thread dona. Não comprova pixels, DPI real do Windows ou aparência do App completo.
- Contexto/RAG vinculado ao assistente atual desde a primeira sessão; inbox autônoma
  local separada do Gemini; recibos distinguem alteração nova, histórico e memória ativa.
  A limpeza de traces/variáveis Tk foi corrigida para fechar/reabrir sem finalizadores
  no worker. Métricas contam os eventos novos sem confundir dedup com aprovação nova.
- Restaurados defaults compatíveis do provider genérico; o perfil autônomo da GUI é
  explícito. Corrigida também uma corrida de leitura no manifesto com timestamps
  Windows idênticos por meio de segunda leitura limitada, sem garantia absoluta TOCTOU.

Veja o [guia prático de memória](<GUIA_MEMORIA.md>). **Não houve inferência real, web
pública, Gemini ou hardware de áudio nesta rodada**; os testes não provam compreensão
infalível do modelo nem ganho de velocidade. Consolidação automática continua suspensa.

### Evidências anteriores — não retestes desta revisão

| Evidência | Estado e alcance |
| --- | --- |
| Suíte histórica anterior à revisão de memória | **388 testes em 23,344 s, `OK (skipped=1)`**. O skip é a criação de symlink sem privilégio Windows. Receita real de testes em snapshot das fontes aprovadas, com mocks e componentes explicitamente reais; não é validação Gemini/hardware ou novo benchmark de modelo. A execução intermediária de 368 testes/31,252 s não é o resultado final. |
| Dependências | `pip check` atual passou. Isso verifica consistência declarada de dependências, não latência ou sucesso de modelo/serviços externos. |
| [VALIDACAO_PROJETO_JOBS.json](<archive/cleanup_2026_11_13/history/VALIDACAO_PROJETO_JOBS.json>) | PASS, 33,317 s no total: duas receitas fixas reais, sequenciais, uma tentativa cada e sem retry, em cópias de 64 fontes Python selecionadas/1.123.317 bytes. Job de testes: 27,019 s incluindo preparação; compilação: 1,782 s, `exitcode=0`, log vazio e 1.852.838 bytes gerados observados. Não seleciona credenciais, modelos ou dados do usuário. |
| Limites e integridade das receitas finais | Ambos os Jobs tiveram 2.147.483.648 bytes de memória, CPU hard-cap 25%, prioridade abaixo do normal e `KILL_ON_JOB_CLOSE` consultados no kernel. Manifestos originais antes/depois e fontes copiadas concordaram; todos os Jobs terminaram, supervisor parou e temporários foram removidos. Cotas de logs/artefatos foram observadas, não são quotas de disco nem benchmark de pressão de CPU/RAM. |
| [VALIDACAO_TAREFAS.json](<archive/cleanup_2026_11_13/history/VALIDACAO_TAREFAS.json>) | PASS anterior, 4,225 s, 6 verificações e 5 Jobs reais no Windows: análise estática, isolamento de import do alvo, ambiente reduzido, compilação de 3 fontes sintéticas e cancelamento de árvore. Naquele teste, fontes do checkout foram só manifestadas/hashadas; a execução final das 64 fontes é o relatório separado acima. |
| [VALIDACAO_CINEMATICA.json](<archive/cleanup_2026_11_13/history/VALIDACAO_CINEMATICA.json>) | PARTIAL geral. Layout/lifecycle automatizados passaram em 40,136 s: App/Tk real e SQLite sintético, três modos × escalas Tk 100/125/150%, nove cenários sem erro geométrico medido, chamada Tk fora da thread ou callback Tcl residual; uma root, identidade e Escape/geometria preservados. Porém a revisão dos PNGs a 100% encontrou marca/subtítulo ausentes na Central e orb/hero ausente no Painel, apesar das métricas de widgets. Causa não comprovada: não se pode declarar a renderização totalmente aprovada. Não é DPI real do Windows nem execução de modelo/dispositivo; falhas anteriores permanecem históricas. |
| [VALIDACAO_WEB_PUBLICA.json](<archive/cleanup_2026_11_13/history/VALIDACAO_WEB_PUBLICA.json>) | PARTIAL: 1/4 probes passou, leitura HTTPS de `docs.python.org/robots.txt` com hash e 916 caracteres serializados. A primeira URL falhou (`fetch_failed`) e duas buscas DuckDuckGo falharam (`http_error`, resposta não 200; sem código específico comprovado). Zero buscas bem-sucedidas; quatro saltos autorizados consumidos, sem retry. A continuação levou 31,532 s. |
| [VALIDACAO_IPHONE.json](<archive/cleanup_2026_11_13/history/VALIDACAO_IPHONE.json>) | Parcial: instalação/versão/driver somente; 4 funções do aparelho não testadas. |
| [VALIDACAO_EVOLUCAO.json](<archive/cleanup_2026_11_13/history/VALIDACAO_EVOLUCAO.json>) | Preserva o PASS histórico de 210,778 s anterior à política comum atual. A nova tentativa é INCONCLUSIVE: nove probes puros passaram, mas perdeu-se o resultado do job gerenciado, sem novo JSON de modelo. Isso não é PASS do modelo atual; não houve retry. |
| [VALIDACAO_GUI.json](<archive/cleanup_2026_11_13/history/VALIDACAO_GUI.json>) | FAILED histórico em 142,269 s: inicialização real Ollama/Whisper em 21,713 s, mas o primeiro envio terminou em `ReadTimeout` no prazo HTTP de 120 s, sem resposta; segundo envio não testado. Transições ociosas de modo preservaram nove identidades/conteúdo e quatro probes sintéticos de política passaram. Cleanup fechou App/worker/supervisor, sem timers Tk residuais; 17 fontes listadas permaneceram estáveis. Uma exceção de callback foi a asserção do validador sobre o timeout, não um novo erro Tcl de layout. Uma tentativa, sem retry ou ampliação de limites. O PASS anterior de 122,521 s permanece somente histórico. |
| [VALIDACAO_LOCAL.json](<archive/cleanup_2026_11_13/history/VALIDACAO_LOCAL.json>) | Histórico do reparo: 24,923 s, texto + WAV/STT/Piper sintético real. Não repetido no perfil atual e sem hardware de áudio. |

Os hashes de um relatório identificam o snapshot medido, não garantem que cada arquivo
permaneça idêntico após ajustes posteriores. O ensaio de layout/lifecycle pertence às
fontes registradas naquela execução; mudanças posteriores no seletor do manifesto não
são um novo reteste visual ou de modelo, nem resolvem a ressalva dos PNGs.

O teste histórico de evolução usou proposta real, aprovação **simulada pelo validador**,
reabertura das bases/nova conversa e recuperação de `7429` e `AUR-5291` de dados
sintéticos. A GUI histórica iniciou Ollama/Whisper, exibiu duas respostas, parou o
worker e desbloqueou o seletor sem chamada cloud. O teste GUI é oculto, com áudio físico,
ações e integrações do desktop desabilitados; não comprova aparência, microfone,
alto-falante ou Gemini. O relatório GUI antigo foi preservado a partir do stdout com
proveniência; o roteiro **atual** salva o JSON automaticamente e conserva um resumo
histórico, sem transformar o PASS antigo em PASS atual.

O manifesto final das receitas tem SHA-256
`a79cf88c07d38250339c908c7a5cc418e39e743356eb5841e42ea8015793558f`; o relatório
preserva entradas, logs e recibos. Compilar verifica sintaxe/bytecode, não imports ou
comportamento. Congelamento das fontes e ausência de modelos concorrentes foram
pré-condições declaradas pelo operador, não um bloqueio de segurança do helper.

Suíte, compilação e `pip check` passaram, enquanto modelo/GUI conservam as ressalvas
acima. Uma falha de cenário não vira aprovação porque outra etapa passou. Não houve
chamada Gemini real nem validação de hardware de áudio nesta entrega; não há benchmark
que justifique prometer melhoria multiplicativa.

Para repetir os contratos sem carregar modelos, feche a sessão e execute uma verificação
por vez. São comandos opcionais, não tarefas agendadas pelo aplicativo:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -B tools\validate_memory_ui.py
```

[validate_memory_ui.py](<tools/validate_memory_ui.py>) usa Tk real e bancos temporários,
sem instanciar o App completo nem carregar modelos. Não execute esse validador junto
da suíte, que também contém testes Tk.

Os roteiros históricos [validate_evolution.py](<tools/validate_evolution.py>) e
[validate_gui.py](<tools/validate_gui.py>) precisam ser adaptados antes de validar esta
revisão: o primeiro ainda compõe um prompt sem o assistente da sessão; o segundo contém
asserções de limites do perfil anterior. Não são comandos de aprovação do código atual.
Preserve os JSONs históricos; uma execução futura com modelos requer novo relatório,
snapshot/configuração explícitos e nenhuma sessão concorrente.
[validate_local.py](<tools/validate_local.py>) é o roteiro de áudio sintético histórico;
executá-lo não comprova microfone ou alto-falante.

## 9. Referências, inspiração e licenças

Os quatro materiais fornecidos foram usados como comparação, não autorização para
executar seus instaladores ou substituir este projeto.

| Referência | Conceito aproveitado | Limite da comparação |
| --- | --- | --- |
| [Guia Matheus Tilli](<C:/Users/Usuario/Downloads/jarvis-guia-de-instalacao-matheus-tilli.pdf>) | Ferramentas verificáveis, começar somente leitura e confirmar em código. | Setup Claude/ElevenLabs não é assistente Windows totalmente offline. |
| [Prompt Pack local](<C:/Users/Usuario/Downloads/Run-Jarvis-Fully-Local-Prompt-Pack.pdf>) | Teste real ponta a ponta, medição e recuperação em outra sessão. | Prompts não são código entregue; a stack Apple/MLX não foi instalada neste Windows. |
| [fullstack-agent](<archive/cleanup_2026_11_13/references/fullstack-agent/fullstack-agent-main/README.md>) | Separação entre memória, voz e ações; preservar dados existentes. | O ZIP inclui instalador/documentação, não todos os repositórios externos completos. |
| [Mark-LVI](<archive/cleanup_2026_11_13/references/Mark-LVI/Mark-LVI-main/readme.md>) | Contratos de providers, limites, confirmação e resultado explícito adaptados ao pipeline. | Sem monitoramento permanente, modelos ilimitados ou garantia de disponibilidade por mero registro de provider. |

A referência Jev/TypeSafe foi usada **somente como inspiração conceitual** para snapshots,
decisões tipadas, validação e abstenção: [models](<https://docs.typesafe.ai/models.md>) e
[model jaggedness](<https://docs.typesafe.ai/model-jaggedness.md>). Não há integração com
SDK/API TypeSafe, chave selecionada, clone do produto ou delegação a agentes Codex/Claude.
Decisões de política não são um novo modelo de chat ou executor autônomo.

Mark-LVI declara CC BY-NC 4.0 e fullstack-agent AGPL-3.0-or-later. Adaptações anteriores
de providers não têm sua licença regularizada automaticamente por esta documentação.
Audite as obrigações antes de redistribuir ou usar comercialmente; isto não é parecer
jurídico.
