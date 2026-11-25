# Jarvis — 0.15.2

O nome do assistente e o nome do usuário ficam em **Central → Personalizar**. Trocar o
nome do assistente muda o título da janela e os textos do programa; o nome do usuário
é opcional e pode ficar vazio.

## Instalação atual — etapa 1 (16/11/2026)

A instalação mantida agora usa **CPython 3.14 x64 no Windows**, um ambiente `.venv`
isolado e dependências transitivas fixadas por hash. Python global não é alterado.
Veja [o guia da fundação](<FUNDACAO.md>) para instalação, diagnóstico, recuperação,
versionamento e os limites da validação. Em outra máquina: instale Python 3.14 x64
com Tcl/Tk e Node.js LTS; execute [1_INSTALAR.bat](<1_INSTALAR.bat>) e depois
[6_INSTALAR_DESKTOP.bat](<6_INSTALAR_DESKTOP.bat>); abra [2_INICIAR.bat](<2_INICIAR.bat>).
O diagnóstico sem abrir o app é [5_DIAGNOSTICO.bat](<5_DIAGNOSTICO.bat>).

## Velocidade — etapa 2 (17/11/2026)

Quatro consultas pessoais simples têm caminho local determinístico, mantendo o
mesmo despachante e suas permissões. No benchmark temporário populado, a mediana
foi 28,2 ms; isso não inclui GUI nem voz. A geração geral com todas as ferramentas
continua lenta e nenhum modelo menor foi aplicado ao perfil pessoal. Veja
[o relatório de velocidade e seus limites](<VELOCIDADE.md>) antes de interpretar
os números como melhoria global.

**Histórico de recursos — atualização de 13/11/2026:** o pipeline local oferece organização pessoal,
lembretes, ideias, rotinas, busca e Git autorizado. Resumos e programação usam
o modelo selecionado na conversa. Experimentos e evidências antigas estão em
`archive/`; os testes mantidos ficam em `tests/`.
Use `4_TESTAR.bat` para regressões selecionadas e `4_TESTAR.bat --ui` para incluir
a interface. O instalador preserva o ambiente existente por padrão; `--recreate`
solicita reinstalação explícita. Veja [limpeza e integração](LIMPEZA_E_RECURSOS_2026-11-13.md).

Versão unificada das etapas 0.10 a 0.15 para Windows. A baseline de instalação
atual é CPython 3.14 x64; as menções antigas a outras versões não validam este lock.

O Jarvis agora pode permanecer residente, acordar localmente pelo próprio nome,
planejar tarefas, controlar elementos acessíveis de aplicativos, acionar rotinas,
consultar pastas autorizadas e analisar o monitor inteiro com visão adaptativa. A
memória 0.9 foi ampliada especificamente para o trabalho no SQL Developer.

## Central 3D e desktop — Observatório

A inicialização, a bandeja e **Ctrl+Alt+J** agora abrem a interface WebGL local,
sem mostrar o chat desktop antigo. O início usa **Painel**, ou **Compacto** se essa
preferência estiver salva. **Central / Painel / Compacto** alternam na mesma página,
sem perder conversa, rascunho ou contexto selecionado. **Painel** é um HUD de
**420×560** no canto, sempre no topo, com conversa e uma pequena esfera. **Compacto**
é somente a esfera **112×112**, transparente: clique para abrir opções e trocar
para qualquer modo; arraste para reposicionar. **Central** volta à janela grande
normal, com grafo e detalhes. Os registros vêm dos dados reais, sem inventar nós.
O host nativo usa o runtime Electron instalado por [6_INSTALAR_DESKTOP.bat](<6_INSTALAR_DESKTOP.bat>)
com npm e lock; depois dessa preparação, os fontes do HUD são sincronizados offline.
Se ele estiver ausente, há recuperação explícita, não uma aba fingindo ser HUD.
**Configurações** abre somente o formulário auxiliar: em Sistema, escolha o modo
de conversa e inicie ou pare a sessão. Durante uma sessão ativa, abre um controle
com **Parar conversa**, sem revelar o chat antigo.
Fechar a interface mostra apenas um pequeno lançador de recuperação, não o painel
antigo, sem encerrar a sessão. Ele permite reabrir um dos modos ou encerrar o Jarvis.
Animação normal é o padrão; **Animação ativa / Movimento reduzido** salva sua escolha.

A Central mostra uma **teia de relações salvas entre memórias ativas**, com tubos
ciano, direção e rótulos. Clique em um nó para destacar seus vizinhos e criar/remover
relações pelos detalhes; agrupamentos por tipo/origem aparecem mais fracos e não
são conexões semânticas inventadas. O volume 3D evita a distribuição uniforme, e o
identificador usa uma retícula orbital no lugar do J gigante.

**Avisos sem som e sem roubar foco:** uma nova proposta de nó aparece nos três modos
com indicação de revisão; tarefa/resposta pronta aparece **só no Compacto**.
Respeitam a preferência de notificações, não expõem conteúdo privado e não aprovam
memórias automaticamente. Eventos repetidos não geram outro aviso de novo nó.

As configurações agora compartilham uma janela com **Conexão, Provedores, Áudio,
Sistema e Conhecimento**: formulários com rolagem, rodapé de ações fixo e navegação
adaptável à largura. **Preferências** abre Sistema; **Modelos** abre Provedores.
Memória e ferramentas auxiliares seguem a mesma paleta, sem mudar suas permissões.

Veja [o guia do novo desktop](<DESIGN_DESKTOP.md>) para uso, capturas reais e limites.
A Central usa Three.js incluído localmente, sem CDN, servidor acessível apenas em
loopback e comandos autenticados. Desenho limitado por agendamento e movimento
reduzido não são promessas de FPS ou RAM. Com zero registros, não há nós de memória.
Os sinais PCM de entrada/saída controlam a animação quando disponíveis; MP3 indica
reprodução sem inventar amplitude. O navegador não inicia outro modelo.

## Recursos avançados e seleção local/remota

O incremento avançado acrescenta perfis de modelo compatível, PTT global
**Ctrl+Espaço**, seleção de entrada/saída e idioma, memória paginada, arquivos com
diário de desfazer, plugins Python aprovados, continuidade opt-in e HUD de vídeo
opcional. Abra **Preferências → Sistema → Skills, arquivos reversíveis, vídeo e modelos…** e os painéis de
voz/continuidade. Google mantém leitura por padrão, com escrita opcional por escopo
e confirmação de cada alteração. A janela de conexões agora recebe o foco modal.

A seleção local/Gemini continua manual. O nome da rota “Pipeline local” é legado:
um perfil compatível remoto só inicia após consentimento de envio/cobrança; isso
não é execução offline. APIs, contas e dispositivos reais precisam de reteste.
Veja as opções nos painéis indicados e os limites no [guia de capacidades](<CAPACIDADES.md>).

## Voz opcional · VoiceStudio / OmniVoice

Em **Preferências → Áudio → Motor de voz local · Piper / VoiceStudio OmniVoice…**,
selecione o VoiceStudio local, informe o ID de um perfil autorizado já preparado e
inicie uma nova sessão local, Econômico ou Live. O VoiceStudio precisa estar instalado e com
**OmniVoice como motor ativo**, em ambiente separado; Piper permanece o padrão.
Sem fallback automático, download de pesos ou criação de perfil pelo formulário.
No Live, a síntese externa aguarda o texto completo; o áudio Gemini descartado
continua podendo ser cobrado. Português e métricas de etapas foram reforçados na
rota local, sem promessa de acelerar o modelo ou o OmniVoice neste PC. Consulte
[o guia de preparação, instalação e limites](<VOICESTUDIO_OMNIVOICE.md>).

## Autoevolução controlada

Abra **Preferências → Sistema → Autoevolução · propostas e habilidades…**.
O modelo selecionado pode preparar novas habilidades declarativas de **texto**;
o Jarvis executa testes com saídas esperadas, mantém a proposta pendente e só
ativa após revisão humana. Versões anteriores podem ser restauradas no painel.
Nenhum Python gerado é executado, nenhum pacote é instalado automaticamente e
o núcleo não é reescrito. Testes de exemplos não comprovam correção geral.
As ferramentas de proposta/execução ficam na rota local; Gemini pode preparar
JSON para importação manual. A ativação exige encerrar a sessão atual e passa
a valer no inventário da próxima sessão, respeitando os limites existentes.
Veja [auto evolução: uso, inspiração e limites](<AUTOEVOLUCAO.md>).

## Estudo noturno local e limitado

Abra **Preferências → Sistema → Estudo noturno local e limitado…**. O recurso fica
**desativado por padrão** e só estuda documentos já presentes no índice de pastas
autorizadas. Ele produz resumos separados e propostas de aprendizado com evidência;
as propostas ficam **pendentes de revisão**, sem alterar pesos do modelo, aprovar
memórias, navegar na web, usar Gemini/nuvem ou executar ferramentas/efeitos.

A janela padrão é 02:00–05:00. O Jarvis precisa estar aberto, ocioso e com o Ollama
nativo local selecionado; ele não acorda o Windows nem roda como serviço oculto.
Limites de duração, documentos, propostas e banco são configuráveis. O estudo para
cooperativamente quando você usa o Jarvis, fecha o programa, sai da janela ou clica
em Parar. Uma geração já enviada ao Ollama pode demorar a responder; o encerramento
tenta descarregar o modelo, mas não promete liberação instantânea de RAM.

## Voz, conexões e tarefas especializadas

O pipeline local agora prepara um próximo trecho Piper enquanto reproduz o atual,
e mantém o núcleo orbital em movimento também no repouso visível. Isso não altera
a velocidade de geração do modelo nem comprova fluidez no alto-falante.

Em **Preferências → Sistema → Conexões, especialistas e conclusões…** há configuração
Google OAuth explícita (Agenda/Gmail com leitura padrão e escrita opcional confirmada), capacidades limitadas de
Blender/FFmpeg, papéis especialistas no mesmo Ollama local e caixa de conclusões.
As tarefas exigem confirmação; rascunho IA não é execução nem entrega final.
Não há leitura autenticada de redes sociais, Codex/Claude instalado ou controle
universal de aplicativos. Dependências/contas não foram instaladas ou autenticadas
por esta implementação. Consulte [capacidades, instalação opcional e limites](<CAPACIDADES.md>).

**Validação deste incremento:** [594 testes em 82,641 s](<archive/cleanup_2026_11_13/history/VALIDACAO_CAPACIDADES_TESTES.json>),
`OK (skipped=1)` por privilégio de symlink, sintaxe de 97 fontes, dependências e hashes
aprovados. O [Piper instalado gerou quatro WAVs válidos](<archive/cleanup_2026_11_13/history/VALIDACAO_VOZ_PIPER.json>) em
15,526 s incluindo carga; sem reprodução. OAuth real, renderizadores reais, inferência
dos especialistas, hardware de áudio e notificações nativas não foram validados.

## Modo local e correção de voz

O modo **Pipeline local — STT→LLM→TTS (offline)** usa Ollama `qwen2.5:7b`,
Whisper `base` em CPU/int8 e Piper `pt_BR-faber-medium`. Os modelos precisam estar
instalados; a execução local não requer uma chave do Gemini. Selecione o modo,
clique em **INICIAR**, aguarde o carregamento e então envie texto ou fale após
**Ouvindo**. Desmarcar a leitura mantém as respostas por texto. Encerre o pipeline
antes de mudar para o Gemini. A seleção é manual; não há fallback automático nem
transferência automática de histórico.

O erro `open() got an unexpected keyword argument 'metadata_errors'` foi reproduzido
na `.venv` e corrigido fixando uma combinação compatível: Faster Whisper 1.2.1 +
PyAV 16.1.0. Não era um problema de Python alpha. Essa combinação foi mantida
no lock atual; se o diagnóstico falhar, [1_INSTALAR.bat](<1_INSTALAR.bat>) recupera o
ambiente preservando o anterior. Use [2_INICIAR.bat](<2_INICIAR.bat>) para iniciar.

## Memória e aprendizado: revisão de integração

A memória não treina o modelo: guarda registros locais em SQLite e recupera os
relevantes por turno. A revisão corrigiu a ligação do contexto no primeiro início e
no reinício, separou a política local da política Gemini e tornou os recibos claros.
Consulte o [guia de memória](<GUIA_MEMORIA.md>) para exemplos e diferenças entre rotas.

**MEMÓRIA** abre **Memórias**; o acesso a aprendizados abre **Pendentes**. A janela
unificada tem três abas: **Memórias / Pendentes / Histórico**, busca, detalhes,
cadastro/edição, revisão e esquecimento. As operações mostram falhas reais em vez de
tratar uma leitura mal-sucedida como lista vazia. Pendência e histórico não são memória
ativa; uma aprovação antiga também não prova que aquele conteúdo ainda esteja ativo.

## Modo autônomo local (experimental, sem mudança da versão global 0.15.2)

Em **Preferências → Sistema**, marque **Autonomia local · memória e pesquisa com limites**,
com a sessão parada, salve e inicie o **Pipeline local**.
A opção vale para a execução atual; não muda o modo Econômico ou o Gemini Live.

- Pesquisa pública sem diálogo por consulta, com limites: 5 saltos HTTP/turno,
  50/sessão e 200/dia UTC, HTTPS, validação de DNS/endereços e TLS. Não é web
  irrestrita: páginas podem falhar e conteúdos remotos nunca autorizam alterações.
- Preferências, projetos, aprendizados e os quatro tipos SQL podem ser autoaprovados
  **somente com evidência literal de 8–500 caracteres da entrada atual confiável**.
  Sessão/turno e revisão ficam no banco. Há no máximo duas tentativas por turno.
  Lembretes/rotinas seguem pendentes. Depois de pesquisar web, não se aprende nem se
  iniciam alterações naquele turno; envie um novo pedido com o fato que quer guardar.
- O recibo `approved` com `memory_active=true` confirma memória ativa; `pending`
  significa revisão; `unchanged` não cria outra alteração; `ok=false` é falha.
  Consulte autoaprovações em **Memórias** e **Histórico**, não só em Pendentes.
- O modelo permanece o `qwen2.5:7b`, contexto **4096**, quatro threads, até 256 tokens
  por geração. `keep_alive=24h` solicita retenção no Ollama entre turnos; não garante
  início instantâneo, consumo menor ou mais inteligência. Parar tenta descarregá-lo.
  A retenção ocupa RAM. No modo normal, a retenção solicitada é de dois minutos.
- Anti-loop: início contado uma vez por entrada, inclusive sem ferramentas; três
  entradas seguidas iguais são recusadas; limite de 50 turnos/sessão e três chamadas
  por nome de ferramenta/turno, além da deduplicação e dos limites do motor. Falhas
  consecutivas podem abrir o circuit breaker. Reinicie a sessão conscientemente,
  não em um ciclo automático de retry.
- Efeitos Windows continuam sujeitos à confirmação e às ferramentas permitidas.
  Não foi criado editor de arquivos, shell livre, autoedição, instalador ou pesquisa
  contínua em segundo plano. Pagamentos, credenciais e ações não declaradas continuam
  bloqueados, não se tornam permitidos após clicar em uma confirmação.

**Consolidação suspensa:** a rotina antiga usava campos incompatíveis do histórico e
não tinha garantia transacional adequada. O agendamento das 03:00 foi removido e os
atalhos da GUI não a executam. O módulo experimental não deve ser aplicado ao banco
real até ser migrado e validado; não há promessa de crescimento ilimitado resolvido.

**Métricas da integração:** quando o modo autônomo é iniciado, eventos de ferramenta
e bloqueio anti-loop registram metadados em JSONL no diretório local do Jarvis. Este
caminho não grava prompt, evidência, consulta web ou argumentos completos; os arquivos
antigos podem conter dados gravados pelo código anterior. O histórico de aprendizado
em SQLite continua contendo evidência/conteúdo para auditoria. Nada disso é criptografado.

**Novo incremento integrado:** a faixa **CENTRAL / PAINEL / COMPACTO** alterna a mesma
conversa e o mesmo runtime, sem carregar outro modelo. Na **CENTRAL**, o grafo mostra
memórias ativas e propostas pendentes, filtros, paginação de 150 nós e detalhes de
origem/evidência. As linhas indicam agrupamento por tipo/origem, não relações semânticas
inferidas. **Esc** volta da central ao painel.

Com a sessão parada, os botões da central abrem:

- **Perfil:** nome, idioma, tom, detalhamento, diretrizes e finalidade, aplicados aos
  três modos. Não altera permissões, confirmações ou pesos do modelo.
- **Analisar:** arquivos explícitos de código/documentos, HTML/CSS, executáveis PE e
  HAR/especificações, com evidências e inferências separadas. Não executa o alvo.
  A leitura de uma URL pública tem consentimento próprio, sem JavaScript ou reprodução visual.
- **Tarefas:** testes e compilação Python do próprio Jarvis, sobre cópia de fontes
  aprovadas. Uma tarefa ativa, até quatro em espera; sem shell livre ou agentes Codex/Claude.
- **iPhone:** diagnóstico e abertura do **Vincular ao Celular**. O pareamento e as
  mensagens/chamadas/notificações ficam no aplicativo Microsoft, não numa API do Jarvis.

A memória local é recuperada por turno. No local normal e nas duas rotas Gemini,
as novas propostas dos nove tipos ficam **Pendentes** para revisão humana. Somente o
modo autônomo **local** pode autoaprovar os sete tipos seguros descritos acima; a
caixa autônoma não altera silenciosamente a política das outras rotas.
O Econômico desabilita aprendizado quando há áudio, mesmo junto de texto. O Live
exige a transcrição de **entrada** daquele turno. No local, a transcrição do Whisper
pode servir como entrada, mas uma transcrição incorreta pode gerar uma proposta errada.
A web normal confirma cada consulta/URL; a autônoma dispensa o diálogo, mas não cotas
nem validações. Nenhuma rota pesquisa diariamente, se autoedita ou instala programas.

O perfil local usa contexto 4.096, quatro threads de LLM, até 256 tokens por geração,
histórico curto e Whisper CPU/int8 com duas threads. São limites de trabalho, não
um teto rígido de CPU/RAM. **Nos testes reais anteriores neste PC as respostas levaram
cerca de 24–125 s:** essa medição é histórica, não um benchmark do incremento atual;
o modelo 7B ainda não é fluido em tempo real. **Na tentativa histórica registrada, o primeiro envio
atingiu `ReadTimeout` de 120 s sem resposta**. O perfil atual passou posteriormente a
300 s por requisição/turno: aumentar o prazo não prova menor latência nem corrige,
por si, a qualidade do aprendizado. Essa falha antiga continua preservada no relatório.

**Limites restantes:** conversa por turnos, sem interrupção da resposta por voz,
sem visão local e sem fallback automático. A web pública ficou parcialmente validada:
uma leitura funcionou, duas buscas falharam e outra página falhou. Não confunda testes
simulados com busca real aprovada. Jobs têm limites Windows
próprios, mas não são sandbox de arquivos/rede nem limitam globalmente Ollama.
Veja o [guia desta evolução](<EVOLUCAO_JARVIS.md>)
para uso, privacidade, cotas e medições, e a [auditoria](<AUDITORIA_JARVIS.md>) para
distinguir evidência real de adaptações experimentais.

## 1. Atualizar sem perder a configuração

**Esta pasta já recebeu o incremento descrito acima:** para usá-lo, feche a instância
antiga e execute [2_INICIAR.bat](<2_INICIAR.bat>) daqui. Não substitua esta pasta pelo
ZIP original, que não contém as alterações. Para uma cópia nova, siga [FUNDACAO.md](<FUNDACAO.md>).
O procedimento abaixo é histórico e não é o instalador reproduzível atual.

1. Encerre o Jarvis antigo pelo **×** ou pelo ícone perto do relógio.
2. Extraia `jarvis-lucas-v0.15.2.zip` em Downloads ou na Área de Trabalho.
3. Abra a pasta nova `jarvis-lucas-v0.15.2`; não misture os arquivos com a pasta
   0.5.1 ou 0.9.
4. Execute **1_INSTALAR.bat**.
5. Execute **3_INSTALAR_MICROFONE.bat**.
6. Execute **2_INICIAR.bat** da pasta nova e confira `0.15.2` no painel e em
   **VERSAO.txt**.

Projeto Vertex, credencial selecionada, consumo, memória e preferências continuam em
`<projeto>\data` (a pasta `data` dentro da pasta do projeto). Não é necessário criar outro projeto, papel IAM ou
conta de serviço.

## 2. O que foi integrado

| Etapa | Resultado nesta versão |
| --- | --- |
| 0.10 — presença | Painel residente, bandeja do Windows, `Ctrl+Alt+J`, `Ctrl+Alt+V` para mostrar um detalhe, inicialização opcional com o Windows e palavra “Jarvis” local. |
| 0.11 — interface | Inspeção de botões, campos, abas, menus e itens expostos pela Acessibilidade do Windows; o alvo inspecionado é preservado durante a confirmação. |
| 0.12 — planejamento | Pedidos com várias ações recebem um plano curto de 2 a 6 etapas antes da execução. |
| 0.13 — rotinas | Gatilho por frase, horário `HH:MM` ou aplicativo em primeiro plano; gatilhos automáticos sempre pedem autorização. |
| 0.14 — conhecimento | Índice local incremental de pastas escolhidas, com busca em SQL, texto, Markdown, código, JSON, PDF e DOCX. |
| 0.15 — visão | Monitor principal inteiro por padrão, janela ativa ou todos os monitores; quadro detalhado sob demanda, imagens repetidas evitadas e pausa em janelas privadas. |
| Visual | Central de tela inteira com nós de memória, painel e compacto na mesma sessão, filtros, paginação, redução de movimento e restauração por Esc. |

O painel fica encaixado à direita e não altera o tamanho das outras janelas. O botão
**—** apenas o oculta quando o modo residente está ligado. O botão **×** encerra o
processo, o microfone e a conexão. O losango controla “sempre acima”; o botão ao lado
alterna o modo compacto. Também é possível abrir, ocultar, falar ou sair pelo ícone
da bandeja.

A correção 0.15.1 permite que mensagens grandes com blocos PL/SQL usem a memória e
o conhecimento local normalmente. Identificadores como `pc_movimento_item_det` e
`pkg_autorizacao_v4.prc_insere_item_af` são priorizados mesmo quando aparecem perto
do fim do texto. Falhas do banco de memória e do índice de arquivos agora também
possuem avisos separados.

A correção 0.15.2 acrescenta um modo SQL estrito: nomes e comportamentos só podem
ser usados quando estiverem comprovados no pedido, tela legível, memória identificada
ou arquivo autorizado. Também abre scripts indexados diretamente no VS Code, navega
no Opera em uma ação única, compartilha o monitor principal por padrão e filtra
ruídos curtos antes que cheguem ao detector de interrupção do Live.

## 3. Configuração recomendada

Abra **Preferências → Sistema** e comece assim:

- mantenha **Memória entre sessões** e **Reconhecer botões e campos acessíveis** ligados;
- efeitos locais e esquecimento exigem confirmação por chamada, mesmo com o controle legado de confirmação desligado;
- use visão do **monitor principal** para mostrar o contexto completo; escolha janela
  ativa quando quiser expor menos conteúdo e gastar menos;
- deixe a visão desligada quando não precisar analisar a tela;
- ative **Residente** e, se quiser, **Iniciar junto com o Windows**;
- treine a palavra “Jarvis” antes de ativar a escuta local.

No treinamento, diga “Jarvis” três vezes durante os nove segundos, com pequenas
pausas. O arquivo local guarda características acústicas, não a gravação original.
É um reconhecedor dependente da voz e experimental: headset, microfone estável e
ambiente silencioso melhoram o resultado. A escuta local não transcreve nem envia o
áudio ao Google; após detectar a palavra, ela abre o modo de voz selecionado. No
**modo ambiente do Gemini**, ao contrário, o áudio é enviado continuamente enquanto
a sessão Live estiver aberta.

## 4. SQL Developer e memória técnica

A memória possui quatro tipos próprios:

| Tipo | Exemplos do que guardar |
| --- | --- |
| Tabela / view SQL | Nome, finalidade, colunas importantes, tipos e chave primária. |
| Relação SQL | Chaves estrangeiras, cardinalidade e colunas que ligam duas tabelas. |
| Consulta SQL | Consulta reutilizável, parâmetros esperados e objetivo. |
| Regra SQL / PL/SQL | Regra de negócio, package, procedure, trigger e efeitos conhecidos. |

Exemplos de fala: “Jarvis, lembre que `PEDIDO.ID_CLIENTE` referencia
`CLIENTE.ID_CLIENTE`” ou “aprenda que a procedure X atualiza o status Y”. Ele usa
registros estruturados e pesquisa a memória por tabela, coluna ou assunto em
sessões futuras. Abra **MEMÓRIA** para revisar, corrigir ou esquecer qualquer item.

Para aprender estruturas maiores, abra **Preferências → Conhecimento**,
adicione a pasta dos scripts e clique em **Salvar e indexar**. Arquivos `.sql`,
`.pls`, `.pks` e `.pkb` são reconhecidos, além de `.txt`, `.md`, `.py`, `.json`,
`.pdf` e `.docx`. No modo econômico e no pipeline local, trechos relevantes entram
na pergunta; no Live e no pipeline local, há também ferramenta de busca somente leitura.
Assim ele consegue
consultar DDLs, joins e packages sem colocar todos os arquivos em cada requisição.
Para criar uma sugestão de memória estruturada, informe a definição no próprio pedido,
por exemplo: “PEDIDO.ID_CLIENTE referencia CLIENTE.ID_CLIENTE; proponha essa relação
como memória SQL usando esta frase como evidência literal”. Confira a proposta em
**MEMÓRIA → Pendentes**. Conteúdo de arquivo ou resumo do modelo, sozinho,
não é evidência de uma fala sua e não autoriza promoção automática à memória.

O Jarvis não deduz a assinatura de uma procedure pelo nome. Se a assinatura ou o
corpo não estiver nos trechos encontrados, ele deve pedir que você abra, anexe ou cole
essa parte em vez de criar parâmetros e variáveis. Isso reduz respostas convincentes,
mas incorretas. Memórias antigas que contradigam a tela ou o arquivo atual devem ser
apontadas como conflito, não usadas silenciosamente.

Limites importantes:

- não há conexão automática ao banco Oracle nem leitura do dicionário de dados;
- ele aprende o que o usuário explicar e o que existir nas pastas autorizadas;
- valores de linhas, senhas, tokens, strings JDBC e credenciais não devem ser
  memorizados;
- o índice fica em `conhecimento.sqlite3`, local e sem criptografia; proteja sua
  conta do Windows e não autorize pastas sensíveis;
- remover uma pasta da lista remove seus documentos do índice na próxima indexação;
- nomes e arquivos que parecem conter credenciais são ignorados.

A memória estruturada fica em `memoria.sqlite3`. Ela não guarda áudio bruto,
capturas ou a conversa completa. No pipeline local, memórias e trechos relevantes
são enviados ao Ollama em loopback; nos modos online, são enviados ao Gemini
quando os recursos correspondentes estão ligados. O mesmo banco pode atender
ambas as rotas: aprovar uma memória local não a torna exclusiva do modo offline.

As três rotas propõem os nove tipos de memória com citação literal de 8–500 caracteres
da entrada atual. Local normal e Gemini deixam pendências; o autônomo somente local
pode autoaprovar tipos seguros, sem aprovar lembretes/rotinas. Pare a sessão e abra
**MEMÓRIA → Pendentes** para aprovar/rejeitar, ou **Memórias ativas/Histórico** para
conferir autoaprovações. Novas propostas têm origem,
sessão e turno; memórias antigas são preservadas, sem inventar proveniência retroativa.
A aprovação é atômica por proposta, não uma transação global de todo lote de ferramentas.
Esquecer um item também remove suas propostas/revisões associadas, mas não apaga com
segurança backups de migração, páginas SQLite/WAL ou dados já enviados ao Gemini.
Veja o [fluxo de aprendizado](<EVOLUCAO_JARVIS.md>).

## 5. Controle de aplicativos

Com **Controle local** e **Controle inteligente** ativos, o Jarvis pode abrir atalhos
do menu Iniciar, focar janelas e usar dois métodos:

1. **Semântico:** inspeciona a interface acessível e aciona um botão, aba, menu,
   item ou campo pelo nome. Depois da inspeção, a janela de destino permanece
   vinculada mesmo enquanto a confirmação do Jarvis está na frente.
2. **Visual/teclado:** clica, rola, digita e usa atalhos ou teclas permitidas.

Para abrir um script no VS Code, primeiro autorize sua pasta em **Preferências → Conhecimento** e clique em **Salvar e indexar**. Depois diga, por exemplo,
“Jarvis, abra `corrige_marca.sql` no VS Code”. O arquivo é resolvido somente pelo
índice autorizado; se houver dois nomes iguais, o Jarvis pedirá o caminho relativo.
Ele informa que a solicitação foi enviada ao editor, sem afirmar que o arquivo ficou
visível antes de receber o resultado do Windows.

Para o Opera, diga “abra `https://...` no Opera”. O foco da janela, `Ctrl+L`, a
digitação do endereço e o Enter formam uma única ação; o modelo não precisa encadear
teclas separadas. Para botões e abas da página ou do navegador, peça primeiro para
inspecionar a interface do Opera. Sites que não exponham controles à Acessibilidade
do Windows ainda exigirão visão e cliques explícitos.

Para cliques por coordenada, selecione visão do **monitor principal**. Em visão da
janela ativa ou de todos os monitores, o Jarvis bloqueia esse clique porque as
coordenadas não teriam a mesma escala; use o controle semântico. Digitação, cliques,
rolagem e teclas aguardam três segundos para permitir a escolha manual da janela.

Opera GX, Bloco de Notas e muitos aplicativos Win32/UWP costumam expor controles
úteis. O SQL Developer é feito em Java e a quantidade de elementos visíveis à
Acessibilidade do Windows varia conforme a instalação; quando um componente não é
exposto, o Jarvis ainda pode focar a janela, usar atalhos permitidos, digitar no
editor selecionado ou analisar a tela. Portanto, “qualquer aplicativo” não significa
controle universal de UAC, telas administrativas, jogos com anticheat, área de
trabalho remota ou interfaces que bloqueiam automação.

Login, pagamento, compra, exclusão, terminal, execução de scripts, credenciais e campos de senha
continuam bloqueados, mesmo sem confirmação. Cada fala aceita no máximo oito chamadas
de ferramenta e uma chamada idêntica não é repetida. O log
`<projeto>\data\acoes.jsonl` não guarda o texto digitado.

## 6. Rotinas e lembretes

Em **MEMÓRIA**, uma rotina pode ter:

- frase gatilho, por exemplo `iniciar modo trabalho`;
- horário opcional no formato `08:30`;
- nome opcional de aplicativo, por exemplo `SQL Developer`.

O Jarvis precisa estar em execução. Uma rotina por horário dispara uma vez naquele
minuto; uma rotina por aplicativo, no máximo uma vez por dia. Antes de iniciar o
Live e enviar o objetivo, aparece uma autorização. O plano e as confirmações de cada
ação continuam valendo. Lembretes usam `AAAA-MM-DDTHH:MM`, aparecem uma vez e, se o
Jarvis estava fechado, são mostrados na próxima abertura.

## 7. Voz, visão e sessão Live

O modo **Natural ao vivo** envia áudio PCM diretamente ao Gemini Live; não usa
Whisper nem uma transcrição intermediária do pedido. A voz padrão é a masculina
**Gacrux**, com diálogo afetivo ativado. Use headset para evitar que o microfone
capte a própria resposta. A sessão não possui corte artificial por minutos ou por
quantidade de falas: quando o serviço fornece retomada, o Jarvis renova a conexão e
mantém o contexto comprimido.

A visão contínua envia JPEG reduzido a no máximo 1280×720, sem criar arquivo de imagem. Ela
transmite um novo quadro quando a imagem muda de modo perceptível ou após dez
segundos. A lista de títulos privados, em **Preferências → Sistema**, pausa a visão quando uma janela
correspondente fica ativa. Fechar uma notificação privada antes da captura ainda é a
proteção mais confiável.

Durante o Live, posicione o cursor sobre o trecho que deseja explicar e pressione
**Ctrl+Alt+V**. O Jarvis envia imediatamente um quadro do monitor principal com até
1920×1080 e marca o cursor com um círculo ciano. O atalho não abre nem coloca o painel
na frente, portanto funciona enquanto o SQL Developer, VS Code ou Opera está ativo.

O áudio Live mede o ruído do ambiente enquanto a conexão abre, usa a sensibilidade
baixa de início de fala do Gemini e exige aproximadamente 160 ms de som vocal contínuo.
Batidas, cliques e estalos curtos são substituídos por silêncio; uma fala real ainda
pode interromper o Jarvis. Eco contínuo do alto-falante pode se parecer com fala, por
isso o headset continua sendo recomendado.

O modo **Econômico** continua disponível para perguntas isoladas ou áudio por turnos.
Ele envia o áudio original e usa a voz `pt-BR-AntonioNeural` para ler a resposta.
Essa leitura envia o texto à Microsoft; desmarque a leitura se não quiser esse envio.

## 8. Vertex AI, permissões e consumo

Mantenha `aiplatform.googleapis.com` habilitada e conceda à identidade usada pelo
Jarvis **Usuário da Vertex AI**, código `roles/aiplatform.user`. O texto usa a região
`global`; o Live usa `us-central1`. Não atribua papéis de Service Agent à conta de
serviço.

O teto preventivo local é **US$ 4 por mês-calendário**. Ele não substitui orçamento,
alerta ou consulta ao faturamento do Google. A sessão Live começa reservando US$ 0,15
e amplia a reserva em passos de US$ 0,15 conforme o uso, sem ultrapassar o teto.
Visão e áudio contínuo aumentam o consumo.

Tarifas de referência verificadas em 09/09/2026:

| Modelo/modalidade | Entrada / 1 milhão | Saída / 1 milhão |
| --- | ---: | ---: |
| Gemini 3.1 Flash-Lite — texto/imagem | US$ 0,25 | US$ 1,50 |
| Gemini 3.1 Flash-Lite — áudio | US$ 0,50 | — |
| Gemini 2.5 Flash Live — texto | US$ 0,50 | US$ 2,00 |
| Gemini 2.5 Flash Live — áudio | US$ 3,00 | US$ 12,00 |
| Gemini 2.5 Flash Live — imagem/vídeo | US$ 3,00 | — |

Consulte [preços oficiais](https://cloud.google.com/gemini-enterprise-agent-platform/generative-ai/pricing),
[autenticação do Vertex](https://cloud.google.com/vertex-ai/docs/authentication) e
[documentação do Gemini Live](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/live-api).

## 9. Solução de problemas

| Sintoma | O que fazer |
| --- | --- |
| Título ainda mostra versão antiga | Encerre o processo antigo e use `2_INICIAR.bat` da pasta `jarvis-lucas-v0.15.2`. |
| Microfone parado/cancelado | Windows 10 → Privacidade → Microfone: permita aplicativos da área de trabalho; depois salve e teste em **ÁUDIO**. |
| `open() got an unexpected keyword argument 'metadata_errors'` | A combinação Whisper/PyAV foi corrigida nesta instalação. Se reaparecer em outra cópia, use o Python da `.venv` e as versões compatíveis indicadas na [auditoria](<AUDITORIA_JARVIS.md>); não recrie o ambiente à toa. |
| Pipeline não inicia | Confira Ollama em execução com `qwen2.5:7b`, Whisper `base` em cache e Piper `pt_BR-faber-medium` instalado. A falha de inicialização agora aparece no painel; não significa que todos os providers registrados estejam disponíveis. |
| Palavra local não acorda | Treine novamente em silêncio, confirme a entrada correta e deixe **Acordar com Jarvis** ligado. |
| `timed out during opening handshake` | Permita WebSocket HTTPS no firewall/antivírus, desligue VPN/proxy para testar e tente outra rede. O Jarvis tenta abrir duas vezes antes de enviar mídia. |
| HTTP 403 | Confira API, projeto, faturamento, acesso ao modelo e `roles/aiplatform.user`. |
| Controle semântico não encontra elementos | Traga o aplicativo para frente e peça para inspecionar novamente. No SQL Developer, use também atalhos/digitação ou visão. |
| Digitação recusada | Não execute o destino como administrador; selecione o campo durante os três segundos. |
| Clique recusado na janela ativa | Mude a área visual para **Monitor principal** ou use o controle semântico. |
| Pasta não retorna resultados | Salve e indexe novamente; confirme extensão suportada e se o arquivo não parece conter credenciais. |
| Memória SQL incorreta | Abra **MEMÓRIA**, filtre pelo nome da tabela e edite ou esqueça o registro. |
| Script não abre no VS Code | Autorize a pasta, clique em **Salvar e indexar**, use o nome exato e confira se o VS Code está instalado. |
| Opera não navega | Deixe uma janela do Opera aberta e peça o endereço HTTPS dizendo “no Opera”; não peça Enter separadamente. |
| Jarvis se interrompe | A 0.15.2 filtra ruídos curtos; para eco ou som contínuo, use headset ou reduza o alto-falante. |

## 10. Evidências históricas e validação da revisão

### Revisão desktop Observatório

A identidade original, a organização das configurações, as capturas e os limites
estão no [guia de design desktop](<DESIGN_DESKTOP.md>). Resultado final: **475 testes
em 43,832 s, `OK (skipped=1)`**, sintaxe de 84 fontes e `pip check` aprovados;
sem erros de finalização Tk nos logs, fontes inalteradas durante o ensaio. O skip
exige privilégio Windows para symlink. Layout/formulários: **42,153 s**, aprovado. Os relatórios próprios
[de layout](<archive/cleanup_2026_11_13/history/VALIDACAO_DESIGN_DESKTOP.json>) e
[de regressões](<archive/cleanup_2026_11_13/history/VALIDACAO_DESIGN_TESTES.json>) separam esta revisão das evidências
anteriores. O ensaio visual cobre três modos × três escalas Tk, mais cinco formulários
reais por escala; testes adicionais cobrem Conexão/Sistema em 640×480 a 150% Tk.
A escala simulada não é DPI nativo do Windows nem benchmark do hardware.

### Revisão anterior de memória e frontend — evidência histórica

- [Validação completa](<archive/cleanup_2026_11_13/history/VALIDACAO_REVISAO_MEMORIA.json>): **447 testes em 23,890 s,
  `OK (skipped=1)`**, sem falhas/erros. O único skip exige privilégio Windows para
  criar symlink. Sintaxe de **75 fontes** verificada e `pip check` aprovado; 26,785 s
  no roteiro completo. Os hashes dessas fontes permaneceram iguais durante o ensaio.
- [Janela de memória](<archive/cleanup_2026_11_13/history/VALIDACAO_MEMORIA_UI.json>): **26 testes aprovados**, 11,104 s
  no roteiro. CRUD, aprovação/rejeição, persistência, fechar/reabrir durante gravação,
  nove layouts (três abas × escalas Tk 100/125/150%) e preservação de estilos.
  Nenhum erro não propagável, `RuntimeWarning` ou acesso Tk fora da thread dona.
  Não é teste de pixels, DPI real do Windows ou da aparência do App inteiro.
- Corrigidos o vínculo do contexto à sessão atual, o isolamento entre autonomia local
  e revisão Gemini, os recibos de memória ativa/pendente/histórica e as métricas dos
  eventos novos. A reabertura travava por referências Tcl/variáveis finalizadas em
  worker; agora traces e variáveis são liberados na thread dona.
- A suíte também revelou uma corrida no manifesto: no Windows uma gravação do mesmo
  tamanho pode conservar o timestamp. Uma segunda leitura limitada verifica o conteúdo;
  isso não é proteção absoluta contra um escritor hostil que altera e restaura o arquivo.

O [guia de memória](<GUIA_MEMORIA.md>) explica como cadastrar, ensinar, revisar e conferir
recibos. Esta rodada **não executou inferência real, chamadas Gemini, web pública ou
hardware de áudio**. Testes de contratos não provam que o modelo sempre escolherá a
ferramenta certa nem que ficou mais rápido. A consolidação legada continua suspensa.

Para reproduzir com relatório e logs próprios, feche a sessão e execute, sem outro
validador Tk em paralelo:

```powershell
.\.venv\Scripts\python.exe -B tools\validate_memory_revision.py
```

### Rodadas anteriores — não são retestes do código atual

Antes desta revisão de memória, a suíte executou **388 testes em 23,344 s: `OK (skipped=1)`**, sem falhas ou
erros; o caso ignorado exige privilégio Windows para criar symlink. Foi executada
sobre um snapshot de 64 fontes Python aprovadas, dentro do supervisor Windows.
Cobre política comum e Live com clientes simulados, SQLite/migração/aprovação/
esquecimento, perfis, limites do pipeline, web simulada, manifestos, análise estática
e Job Objects reais. `pip check` passou. Não comprova chamadas Gemini, dispositivos
de áudio, busca pública nem respostas do modelo real.

Evidências adicionais separadas:

- [Receitas reais do projeto](<archive/cleanup_2026_11_13/history/VALIDACAO_PROJETO_JOBS.json>): **aprovadas**, testes e
  compilação sequenciais sobre as 64 fontes do manifesto GUI. Jobs de 27,019 s e
  1,782 s, respectivamente; 33,317 s no validador completo. Em ambos, limites de
  2 GiB/25% de CPU, prioridade abaixo do normal e kill-on-close foram consultados
  no kernel. Fontes originais/copiadas mantiveram os hashes; cleanup concluído.
  Esses limites não são sandbox de arquivos/rede nem se aplicam ao serviço Ollama.
- [Tarefas Windows — fixtures](<archive/cleanup_2026_11_13/history/VALIDACAO_TAREFAS.json>): seis verificações aprovadas; inclui
  análise CLI, compilação de **três arquivos sintéticos**, limites consultados no
  kernel e encerramento de processo/filho/neto antes da inferência. Não é benchmark
  de CPU/RAM nem execução completa da suíte dentro do novo botão Tarefas.
- [Web pública](<archive/cleanup_2026_11_13/history/VALIDACAO_WEB_PUBLICA.json>): **parcial**, uma leitura HTTPS pública
  aprovada e duas buscas com resposta HTTP não-200, além da falha inicial de outra
  página. Quatro saltos reservados no total, sem novas tentativas ou evasão de TLS.
- [iPhone](<archive/cleanup_2026_11_13/history/VALIDACAO_IPHONE.json>): aplicativo instalado e driver BLE detectados;
  pareamento, chamadas, mensagens e notificações continuam **NÃO TESTADOS**.
- [Evolução/memória com modelo](<archive/cleanup_2026_11_13/history/VALIDACAO_EVOLUCAO.json>): **inconclusiva** naquela
  rodada: nove verificações puras passaram, mas o job perdeu o resultado final no
  harness. Não há aprovação atual do cenário de três turnos nem repetição automática.
- [GUI com modelo real](<archive/cleanup_2026_11_13/history/VALIDACAO_GUI.json>): **falhou** em 142,269 s. Ollama/Whisper
  iniciaram em 21,713 s; o primeiro envio atingiu `ReadTimeout` de 120 s, sem resposta
  completa. O segundo envio não foi executado. Alternância de modos, quatro recusas
  sintéticas de política, hashes e encerramento passaram; não substituem a resposta
  que faltou. Os resultados históricos de 210,778 s e 122,521 s não validam o código novo.
- [Interface cinematográfica](<archive/cleanup_2026_11_13/history/VALIDACAO_CINEMATICA.json>): **parcial**. Nove cenários
  passaram nas medidas de geometria/lifecycle em 40,136 s, sem modelo/rede/áudio, mas
  a revisão dos PNGs a 100% encontrou marca/subtítulo ausentes na Central e orb ausente
  no Painel. A causa não foi comprovada. Escalas Tk simuladas não são DPI real do
  Windows; medidas de widgets corretas não comprovam todos os pixels renderizados.

O [teste de áudio](<tools/validate_local.py>) preserva a validação histórica de
Ollama/Whisper/Piper; não foi repetido como benchmark do perfil novo. Hardware de
áudio e chamadas Gemini não foram validados nesta entrega. As respostas históricas
de modelo real levaram cerca de 24–125 s; não há promessa de voz em tempo real.
Veja a [auditoria](<AUDITORIA_JARVIS.md>) e o [guia de evolução](<EVOLUCAO_JARVIS.md>).
Para repetir a suíte:

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```
