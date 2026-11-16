# Análise do Jarvis — 13/11/2026

O Jarvis tem uma base ampla e aproveitável. Já reúne conversa local/remota, memória revisável, conhecimento em arquivos, automação Windows, conectores Google, tarefas em background, voz e uma interface própria. O próximo salto de qualidade depende principalmente de integrar e estabilizar essas partes, tornando previsíveis as tarefas pessoais completas.

Minha avaliação: é um protótipo avançado em funcionalidades, ainda com lacunas de integração, distribuição e confiabilidade para uso diário abrangente. Não atribuí uma nota numérica porque não houve benchmark real de modelos, hardware e tarefas pessoais.

## Alcance e evidências desta análise

Examinei os pontos de entrada, o núcleo, armazenamento, políticas, provedores, voz, conectores, jobs, evolução, estudo noturno, interfaces e testes. Fiz reproduções com dados sintéticos. Não alterei código funcional, configurações pessoais ou memórias e não removi arquivos. Foram criados somente este relatório e a pasta de evidências da auditoria.

- Raiz: 204 arquivos Python, dos quais 118 começam com test_; 86 outros arquivos Python, cerca de 34.099 linhas. A pasta tests contém outros 90 arquivos Python. Essas contagens descrevem organização, não qualidade.
- jarvis.py: 3.013 linhas; actions.py: 1.890; central_web.js: 2.463. O acoplamento é relevante, mas tamanho sozinho não demonstra defeito.
- 302 fontes Python passaram em análise sintática; quatro fontes JavaScript passaram em node --check.
- Rodada selecionada de 63 módulos: **1.013 testes em 271,396 s; 2 falhas, 46 erros e 3 skips**. Não é a suíte completa nem um PASS global.
- Os 46 erros compartilham a importação de StudyWebError: o teste de estudo noturno registra um stub incompleto em sys.modules antes da execução dos outros módulos. Isso não demonstra 46 defeitos independentes do aplicativo.
- Inicialização isolada em processo limpo: **5 testes passaram em 16,017 s**. Exercita construção Tk com serviços simulados; não comprova instalação em outra máquina ou conversa real.
- As duas falhas Python selecionadas são compatíveis com contratos de teste antigos: especialistas esperam 3 papéis, mas o código oferece 7; evolução espera exceção na listagem de habilidade corrompida, enquanto o código atual omite a habilidade inválida. A execução da habilidade continua fazendo verificação. É necessário decidir e atualizar o contrato, sem enfraquecer a verificação.
- HUD Node: **7 testes, 5 passaram e 2 falharam**. A ponte ganhou métodos ausentes da expectativa e o processo simulado não fornece process.env.
- pip check passou fora do sandbox: **No broken requirements found**. Os erros iniciais de ctypes dentro do sandbox não são evidência de instalação Python quebrada.
- Hashes das fontes da rodada permaneceram iguais. Também comparei 300 arquivos de texto carregados durante a análise: nenhuma alteração encontrada.

Não invoquei modelos reais, OAuth, contas Google, envio de mensagens ou ações de desktop. O construtor do aplicativo, porém, inicia uma thread de clima capaz de tentar rede automaticamente; por isso esta auditoria **não comprova ausência de tráfego externo**. Não houve validação física de microfone, saída, eco, qualidade do modelo ou exploração de segurança.

Evidências: [resultados](archive/cleanup_2026_11_13/history/validation_audit_2026_11_13/results.json), [contratos](archive/cleanup_2026_11_13/history/validation_audit_2026_11_13/unittest_verified.txt), [inicialização](archive/cleanup_2026_11_13/history/validation_audit_2026_11_13/startup_isolated.txt), [HUD](archive/cleanup_2026_11_13/history/validation_audit_2026_11_13/native_hud_verified.txt), [reproduções adicionais](archive/cleanup_2026_11_13/history/validation_audit_2026_11_13/extra_probes.json) e [inventário de disco](archive/cleanup_2026_11_13/history/validation_audit_2026_11_13/directory_inventory.json).

## Correções prioritárias

| Prioridade | Achado e evidência | Consequência e correção proposta |
|---|---|---|
| P0 | Existe JSON de conta de serviço com private_key na raiz: fifth-mechanism-507311-b7-975041de043c.json. Confirmei apenas tipo e presença da chave, sem reproduzir valores. | Retirar credenciais da árvore distribuível, usar armazenamento seguro/ADC e proteção contra inclusão em backups ou pacotes. Se já foi compartilhada, fazer rotação/revogação. Não há evidência nesta análise de vazamento público. |
| P1 | Meteorologia inicia automaticamente em SystemMetrics.start, chamado pela inicialização da Central. system_metrics.py:123,185,320,575; central_web_host.py:97. | A rota descrita como offline não controla toda saída de rede. Separar métricas locais de clima remoto, adicionar preferência explícita de rede e bloquear a consulta quando offline. Carregar configuração antes de iniciar threads. |
| P1 | actions.py:1143,1154,1180,1193 chama MemoryStore.criar_lembrete, esquecer_memoria e criar_rotina, que não existem. A criação de lembrete reproduziu AttributeError. | Corrigir os adaptadores para a API real de armazenamento, com confirmação, recibos e regressões. Não basta disponibilizar essas ferramentas ao modelo: atualmente há chamadas quebradas. |
| P1 | memory.py:723 monta FROM memories AND kind='lembrete' quando apenas_ativos=False. | listar_lembretes(False) falha com OperationalError: near AND. Construir as condições em conjunto e usar WHERE sempre. |
| P1 | knowledge.py:296–327 aplica LIMIT 100 antes de calcular relevância. | Em 101 documentos sintéticos, o documento com todas as palavras buscadas ficou fora dos candidatos. Ordenar por relevância antes do limite, preferencialmente usando índice de busca. |
| P1 | knowledge.py:402–454 adiciona o filtro de extensão à lista de condições unidas por OR. | Pedi .sql e recebi .py na reprodução. Expressar (termos de busca) AND extensão; também evitar que uma extensão sozinha seja considerada correspondência da consulta. |
| P1 | native_hud/main.cjs:286 usa sandbox:false; native_wrapper.py:157 adiciona --no-sandbox. Manifests declaram Electron 18 e 31 em locais diferentes. | Restaurar sandbox, manter IPC restrito e homologar uma única versão suportada de Electron. Não foi demonstrada exploração, mas o isolamento foi explicitamente desabilitado. |
| P1 | tests/test_native_wrapper.py:29 altera constantes do Nativefier, mas não ELECTRON_BUILD_DIR/ROOT usados pelo wrapper atual. | O teste pode escrever fontes sintéticas no build real. Foi excluído da rodada selecionada. Isolar todos os destinos antes de restabelecer a execução global. |
| P1 | tests/test_night_study_host.py:53–57 registra um módulo falso global com contrato incompleto e sem restauração. | Causa contaminação de importação e os 46 erros observados. Usar patch com escopo e interfaces atualizadas; testar o backend real separadamente. |
| P2 | native_wrapper.py:123 gera launcher para electron_build/resources/app, caminho ausente no inventário. | O launcher manual pode falhar, embora a rota Python use electron_build diretamente. Corrigir o destino e testar instalação limpa. |
| P2 | native_wrapper.py:185–187 grava a URL autenticada no nativefier.json no fallback SEA. | Contradiz a expectativa de token apenas efêmero. Remover o fallback ou transmitir o token por canal efêmero, com limpeza e teste de ausência em disco. |
| P2 | MemoryStore.buscar_arquivos, memory.py:851, acessa self.knowledge inexistente e passa max_results à busca que recebe limit. | Método redundante e quebrado, reproduzido por AttributeError. Centralizar busca em KnowledgeBase e remover/adaptar esse atalho após conferir referências. |
| P2 | memory.py:740–751 grava vencimento, prioridade e tags dentro de texto; due_at fica NULL. | A informação fica difícil de filtrar e usar num agendador. Criar campos estruturados para tarefas, sem confundir vencimento com lembrete automático. |
| P2 | LocalActions.read_only só reconhece inspecionar_interface, actions.py:624. | Consultas de tarefas/lembretes/Git ficam classificadas como efeitos. Classificar por capacidade e exigir consentimento conforme privacidade e efeito real. Não liberar leituras privadas indiscriminadamente. |

P0: proteger antes de compartilhar ou distribuir. P1: corrigir antes de ampliar autonomia e adotar como assistente principal. P2: consistência e manutenção.

A recomendação de manter chaves fora do código e de revogar chaves expostas está alinhada à [documentação Google](https://docs.cloud.google.com/iam/docs/best-practices-for-managing-service-account-keys). A restauração do sandbox e a atualização do runtime seguem as [orientações Electron](https://www.electronjs.org/docs/latest/tutorial/security) e sua [política de suporte](https://www.electronjs.org/docs/latest/tutorial/electron-timelines).

## Onde a integração limita a utilidade

**Há 37 ações declaradas em actions.py, mas a rota local seleciona somente 9 delas.** jarvis.py:1999–2003 permite abrir aplicativo/pasta/site/arquivo, volume, foco, inspeção e dois controles semânticos. Tarefas, conclusão de tarefas, ideias, Git, resumo diário e ferramentas de programação desse módulo ficam fora dessa lista.

A rota local ainda possui memória, arquivos, aprendizado e extensões próprias. Portanto, isso não significa que perdeu toda função pessoal: ela pode consultar memórias e propor registros de tarefa/ideia. O problema é não oferecer um serviço completo e consistente de criar, consultar, concluir, editar e acompanhar esses objetos. Algumas exclusões, como clique cego, são limites intencionais e não devem ser removidas em bloco.

**Os três modos representam produtos diferentes dentro do mesmo aplicativo.** Conversa, ferramentas, leitura privada, voz e continuidade passam por caminhos distintos. O usuário precisa entender qual rota aceita sua tarefa. O desejável é selecionar voz/modelo e continuar usando os mesmos serviços e os mesmos recibos, com restrições explícitas por privacidade e capacidade.

**O agendamento depende da interface aberta.** jarvis.py:1475 verifica lembretes a cada 15 segundos, apresenta caixas modais e encaminha rotinas para Natural ao vivo. Isso introduz dependência de nuvem em rotinas potencialmente locais. A rotina por horário depende de acertar o minuto; não há recuperação geral de execuções perdidas. O lembrete é marcado como done no banco antes de confirmar sua entrega na interface, em memory.py:613–628. Recomendo outbox persistente de notificações com tentativas, confirmação de entrega e deduplicação, além de um agendador independente da janela.

**Os bloqueios após dados privados protegem o histórico, mas interrompem fluxos pessoais importantes.** Ler e-mail e responder, pesquisar e salvar um resultado, ou ler agenda e reorganizar o dia precisam de etapas controladas. Hoje vários desses passos exigem encerrar a sessão. A solução proposta é separar dados não confiáveis de intenção autorizada e apresentar o payload exato de escrita ao usuário em uma etapa independente. Remover os bloqueios sem esse desenho ampliaria o risco.

**Memória e arquivos compartilham um único interruptor em LocalAssistant.** Desabilitar memória também remove a busca de conhecimento autorizado. Separar permissões para perfil pessoal, histórico de conversa, documentos, conectores e aprendizado tornaria o comportamento compreensível.

**Os limites reais não têm uma única origem.** get_autonomous_engine_config é usado no pipeline mesmo sem autonomia e fixa 256 tokens, 300 segundos e 12 chamadas; SessionPolicy da aplicação mantém padrão de 8 chamadas; a identidade exibe outros valores fixos. O perfil do modelo também contém limites próprios. Unificar configuração efetiva e apresentá-la no diagnóstico. Contexto de 4.096 tokens, histórico e schemas de ferramentas precisam compartilhar orçamento calculado, e não apenas limites de caracteres independentes.

## Memória e conhecimento

Preservaria SQLite, revisão, proveniência, backups de migração, relações explícitas, limites e proteção contra repetição. São partes úteis do projeto.

A busca de memórias compara palavras em Python e percorre os registros ativos. A busca de arquivos usa LIKE e recortes de documentos. Isso pode funcionar para poucos arquivos, mas deve evoluir em etapas:

1. Corrigir relevância, filtro de extensões e normalização de acentos.
2. Indexar trechos menores com referência a arquivo, posição, data e hash.
3. Usar busca lexical indexada com ranking e medir qualidade de recuperação.
4. Acrescentar embeddings somente se um conjunto de consultas demonstrar ganho sobre essa base.
5. Separar preferências estáveis, fatos de projeto, eventos de conversa e tarefas; registrar validade e conflitos.

Não basta guardar mais informação. O assistente precisa recuperar o fato correto, mostrar sua origem e reconhecer quando não tem evidência.

A consolidação antiga está corretamente suspensa na aplicação. A reprodução em banco temporário encontrou no such column: decided_at; o esquema atual usa reviewed_at. Há também operações com commits separados e uma heurística de duplicação baseada em tipo + conteúdo que pode unir registros com títulos/contextos diferentes. Manter o arquivo fora do caminho ativo até existir migração, transação, prévia e desfazer testados.

## Voz, desempenho e escolha de modelos

A separação STT → LLM → TTS é uma boa base e Piper pode continuar como opção simples. VoiceStudio deve ser opcional e carregado sob demanda. Não há motivo para descartar suporte de voz apenas porque existem várias rotas.

No pipeline local, o engine espera llm.chat terminar antes de entregar resposta e iniciar a síntese final. Segmentar o TTS não oferece fala desde o primeiro token. Para conversação mais natural, priorizaria streaming de texto, síntese por frases completas, interrupção por fala, cancelamento e prevenção de eco. Cada etapa precisa ter teste audível, não apenas WAV não vazio.

_ask_llm de actions.py usa diretamente localhost e qwen2.5:7b, com configuração própria. Isso ignora o perfil escolhido e pode fazer o modelo chamar novamente outro fluxo para tarefas que ele já consegue responder. Encaminhar inferência por uma interface comum e manter delegação somente onde uma medição mostrar ganho.

Os sete especialistas atuais são papéis do serviço Ollama configurado, não sete inteligências independentes. Podem ser úteis para esquemas/rascunhos específicos. Revisão, tradução e resumo simples normalmente podem usar a conversa principal; não ampliar o número de agentes como objetivo isolado.

Medir separadamente: carga fria/quente, transcrição, recuperação, primeira resposta visível, primeiro áudio audível, duração total, cancelamento, memória e CPU em repouso. Registrar p50/p95, taxa de conclusão e falhas por cenário. Não recomendo um modelo maior ou GPU sem medir este computador e a qualidade das tarefas.

O HUD usa polling de estado e animações contínuas quando visível; há também métricas locais frequentes. Medir consumo real e reduzir trabalho em repouso. Temperaturas e gráficos devem ser recursos opcionais, sem atrasar conversa ou iniciar rede automaticamente.

## O que manter, consolidar e arquivar

| Grupo | Recomendação |
|---|---|
| Políticas, confirmação, checkpoints e recibos | Manter. Centralizar sua aplicação em um executor de ferramentas comum. |
| Memória, aprendizado e conhecimento | Manter módulos separados por responsabilidade, compartilhando migrações e contratos claros. |
| Central/Painel/Compacto | Manter como apresentações da mesma sessão. Consolidar fluxos e estado. |
| WebGL e implementações Tk de visualização | Escolher a principal e manter fallback pequeno. Adiar novos efeitos visuais até os fluxos pessoais funcionarem. |
| providers.py, registry local, gemini_ladder.py e integração extra em core.py | Unificar interfaces. A ladder não dirige a conversa principal, mas sua UI de status pode sugerir que o faz. Remover status enganoso e interfaces sem uso após mapear consumidores. |
| SmartCache e persistência de autonomia | Não encontrei conexão de SmartCache/AutonomousStateManager ao fluxo principal. Integrar com invalidação comprovada ou arquivar; evitar cache de respostas pessoais sem contexto/validade. |
| GeminiSearchFallback | Está implementado como return []. Remover do inventário funcional ou implementar de verdade com consentimento e fontes. |
| Ferramentas de gerar/refinar/resumir via outro LLM | Consolidar com o modelo da sessão; manter apenas tarefas que exijam isolamento ou validação próprios. |
| Consolidador antigo | Manter arquivado, fora da interface funcional, até reparo completo. |
| Nativefier/SEA e Electron atual | Homologar um único empacotamento e remover o legado quando a recuperação estiver comprovada. |
| 118 scripts test_ na raiz e 71 .bat | Separar testes reais, diagnósticos e experimentos; reduzir para poucos comandos documentados. Não executar indiscriminadamente os scripts de teste da raiz. |
| 16 ambientes .venv* | Manter o ambiente principal e os necessários a reprodução. Os 15 extras somam aproximadamente 17,4 MiB: o maior benefício da limpeza é clareza. |
| Builds | electron_build ocupa cerca de 964 MiB; o Nativefier legado tem pelo menos 232 MiB acessíveis. Investigar duplicação entre runtime e dist antes de apagar qualquer cópia necessária. |
| data, SQLite, backups e modelos Piper | Preservar. Fazer inventário de qual pasta de dados está realmente ativa antes de limpeza/migração. |
| VALIDACAO_*.json e capturas antigas | Guardar como histórico datado, fora do diretório operacional. Não usar como aprovação da versão atual. |
| Mark-LVI e fullstack-agent | Manter como referências em pasta própria; não confundir repositórios de referência com código executado pelo Jarvis. |

O comentário de web_research.py que afirma ausência de busca Gemini está desatualizado: há [Grounding with Google Search na API oficial](https://ai.google.dev/gemini-api/docs/google-search). Isso não transforma o placeholder atual em integração; exige implementação, limites, tratamento de citações e testes próprios.

## Instalação, distribuição e organização

O instalador recria .venv por padrão, baixa get-pip.py e instala todas as dependências de voz. Uma reinstalação simples pode destruir o ambiente que estava funcionando e produzir outro conjunto de versões.

Proposta: instalação idempotente; recriação explícita; dependências travadas para o ambiente homologado; perfis básico, voz local e conectores; verificação de saúde antes de iniciar; atualização com retorno à versão anterior. A dependência PyAV limitada por regressão comprovada deve ser preservada até novo teste.

A pasta não tem .git próprio nem .gitignore. A consulta Git reconheceu **C:/Users/Usuario como raiz**, com **zero arquivos rastreados dentro de Jarvis**. A credencial não está rastreada nesse índice. Isso não é um histórico de versões do projeto. Criar um repositório com escopo Jarvis e exclusões explícitas antes de reorganizações amplas; não adicionar a pasta pessoal inteira.

Estrutura sugerida para uma migração gradual:

- jarvis/domain: tarefas, lembretes, agenda, contatos, memória e perfis.
- jarvis/application: sessão, planejamento, executor, confirmações, agendamento e eventos.
- jarvis/integrations: modelos, STT/TTS, Google, Windows e arquivos.
- jarvis/ui: apresentação web e configurações.
- tests/unit, tests/integration e testes manuais de hardware separados.
- tools: diagnóstico e manutenção realmente suportados.
- archive: experimentos e evidências históricas.

Evitar apenas mover arquivos sem reduzir dependências. Primeiro definir interfaces e cobrir os fluxos existentes; depois migrar por serviço.

## Arquitetura recomendada

Um núcleo de sessão recebe texto ou fala, recupera contexto autorizado, escolhe o modelo conforme política explícita e solicita ferramentas a um executor único. O executor valida argumentos, verifica permissões, solicita confirmação quando necessária e retorna recibos. Interface, voz e notificações consomem os mesmos eventos.

O agendador persiste intenções e execuções independentemente da janela. Dados de e-mail, web e documentos permanecem separados da autorização para agir. Trocar de modelo não transfere dados privados à nuvem automaticamente.

Para plugins Python, aprovação e hash não oferecem isolamento de processo. Manter plugins confiáveis como opção avançada; para ampliar autonomia, executar extensões em processo separado, com capacidades limitadas, prazos e acesso explícito a arquivos/rede. Não abrir shell irrestrito como substituto da integração.

## Roteiro orientado ao seu uso pessoal

| Etapa | Entregas | Critério de aceite |
|---|---|---|
| 1. Base confiável | Credenciais fora do projeto; clima com opt-in; consertos de lembretes/busca/filtros; testes isolados; launcher e versão de runtime consistentes. | Reproduções passam; nenhum teste escreve no build real; suíte com escopo e resultados atuais publicados. |
| 2. Organização pessoal | CRUD completo de tarefas/lembretes/rotinas; prazos estruturados; notificações persistentes; agendador independente. | Criar por voz/texto, reiniciar o Jarvis e ainda receber/consultar/concluir corretamente. |
| 3. Agenda, e-mail e arquivos | Briefing do dia; conflitos de agenda; rascunhos de e-mail; pesquisa com fontes; documentos úteis. | Ler → preparar → revisar → executar com payload exato, recibo e sem duplicação após falha. |
| 4. Conversa e desempenho | Ferramentas comuns entre rotas; streaming; interrupção; orçamento de contexto; seleção de modelo por tarefa e privacidade. | Mesma tarefa produz efeitos equivalentes nas rotas compatíveis; latência e qualidade medidas em cenários reais. |
| 5. Expansão | Automação por aplicativo, integrações de programação, acesso pelo celular e proatividade selecionada. | Só ativar cada capacidade após teste ponta a ponta e definição de suas permissões. |

Começaria pelos seguintes cenários de aceite, que têm mais valor cotidiano que novos painéis:

1. “Me lembre amanhã às 9h”, com confirmação do horário e entrega após reinício.
2. “Organize minhas tarefas da semana”, sem criar duplicatas e preservando prioridades.
3. “Como está meu dia?”, combinando agenda, tarefas e lembretes autorizados.
4. “Prepare uma resposta a este e-mail”, mostrando o rascunho antes do envio.
5. “Encontre a regra deste projeto”, mostrando arquivo e trecho de origem.
6. “Pesquise este assunto”, trazendo links e distinguindo fatos de hipótese.
7. “Abra meu ambiente de trabalho”, como rotina explícita e repetível.
8. “Pare”, interrompendo voz e impedindo novas ações, com estado final visível.
9. “O que você sabe sobre mim?”, permitindo corrigir e apagar registros.
10. “Continue aquela tarefa”, retomando estado persistido sem repetir efeitos já realizados.

Contatos, notas rápidas, preferências, anexos e geração de documentos podem vir depois desses fluxos básicos. Para programação e Oracle/SQL, evoluir os serviços com leitura autorizada de arquivos, evidência de schema e execução em ambiente de teste; o estado atual não oferece um agente de programação completo. Para celular, planejar um canal autenticado de notificações/comandos e reconhecer os limites das APIs do dispositivo.

Não classifico Blender, FFmpeg, grafo, estudo noturno ou voz personalizada como inúteis. Eles devem ser opcionais e ter prioridade proporcional ao seu uso. Expansões de autoevolução, novos especialistas e animações ficam depois da estabilidade da rotina pessoal.

A primeira implementação recomendada é um pacote pequeno: proteger credenciais, desligar rede implícita em modo offline, reparar os adaptadores de lembretes e as duas buscas, corrigir o isolamento dos testes e entregar uma lista única de capacidades realmente disponíveis. Em seguida, fechar o fluxo de tarefas e lembretes persistentes.
