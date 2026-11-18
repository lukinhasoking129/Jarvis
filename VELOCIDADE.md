# Etapa 2 — velocidade: ganhos entregues e limite ainda aberto

## Estado da entrega

**Parcial, não homologada para conversa geral rápida.** Quatro consultas pessoais
simples agora têm um caminho determinístico, sem esperar duas gerações do LLM.
A geração livre com o inventário completo continua lenta neste computador.
Não houve troca silenciosa do perfil de modelo, redução das permissões de segurança,
fallback para nuvem nem envio de dados pessoais nos benchmarks.

## Hardware observado

- Windows, Intel Core i5-10310U: 4 núcleos físicos / 8 lógicos.
- Aproximadamente 24 GiB de RAM instalada/utilizável pelo sistema.
- Intel UHD integrada; nenhuma GPU dedicada identificada.
- Ollama 0.40.16. Os ensaios usaram CPU, 4 ou 8 threads e `num_gpu=0`.

O hardware tem memória para os modelos ensaiados, mas isso não demonstra capacidade
de responder rapidamente a prompts longos. Pesos, contexto, instruções, schemas e
número de gerações contribuem para a latência.

## O que já está integrado

### 1. Quatro leituras frequentes sem geração de texto pelo modelo

Em uma **nova sessão local**, com idioma do perfil `Português do Brasil`,
`Português brasileiro` ou `pt-BR`, experimente exatamente:

- `Mostre minhas tarefas pendentes.`
- `Mostre meus lembretes ativos.`
- `Mostre minhas ideias.`
- `Mostre minhas rotinas.`

Também há formas estritas de listar tarefas concluídas/todas e lembretes todos.
Pedidos compostos, filtros não suportados, imagens, outro idioma de perfil e
perfis remotos continuam no caminho normal. O reconhecedor é uma lista fechada,
não um interpretador genérico de intenções.

O caminho rápido **não amplia permissões**: primeiro recupera o contexto do turno,
valida o schema e o inventário congelado e chama o mesmo despachante do aplicativo.
Cancelamento, bloqueio de dados privados, memória desativada e demais verificações
do host continuam aplicáveis. Somente recibos reais com `ok=true` fornecem dados.
Não há escrita, autorização automática, nova tentativa ou resumo inventado.

A apresentação é literal e limitada; pode mostrar aviso de truncamento. O histórico
mantém IDs e resultados das ferramentas, com o orçamento normal de contexto. Uma
regressão com 50 tarefas garante que o corte do histórico não transforme uma leitura
bem-sucedida em erro de apresentação.

### 2. Aquecimento sem competição inesperada

Abrir a interface não escolhe mais o primeiro Qwen instalado nem inicia outro
pedido HTTP de aquecimento por fora do runtime. O aquecimento do provedor
explicitamente selecionado ao iniciar uma sessão continua existindo. Isso remove
uma fonte de concorrência; **não é uma medição de redução no tempo de abertura**.

### 3. Ajustes de recursos preservados

O formulário de modelo agora carrega o perfil selecionado e preserva contexto,
threads, GPU, limite de tokens, temperatura, top-p, timeout e keep-alive ao editar
a conexão. O pipeline respeita o limite de tokens e a temperatura do perfil,
inclusive nas gerações após ferramentas. O engine genérico conserva 0,7 como
padrão quando não há configuração explícita; o host transmite o perfil validado.
Valores booleanos, não finitos e fora de 0–2 são rejeitados. Essa correção elimina
uma divergência de configuração/reprodutibilidade, **não comprova ganho de latência**.
Não aumenta contexto nem substitui o modelo sem seleção explícita. Os benchmarks
sintéticos registrados usam temperatura 0; não foram refeitos por esta correção.

### 4. Prompt compacto experimental, desativado

O compositor alternativo tem testes de instruções e preserva as políticas. Sem
ferramentas, o texto padrão caiu de 4.577 para 2.998 caracteres. Isso não demonstrou
latência aceitável com todas as capacidades; portanto **não foi ligado ao runtime**.
Identidade, schemas e cláusulas de recursos ainda têm custo. Menos caracteres não
é, por si só, prova de qualidade ou de aceleração.

## Medições reproduzíveis

### Consultas determinísticas: resultado aprovado no escopo medido

Última execução em 17/11/2026, com configuração de orçamento usada pelo host:

| Escopo | Amostras | Mediana | p95 | Máximo | Critério local |
|---|---:|---:|---:|---:|---|
| 20 registros de cada tipo, 80 registros temporários no total | 40 | 28,2 ms | 41,7 ms | 44,7 ms | Todas abaixo de 1 s: PASS |

Fonte: [resultado populado](<reports/speed/personal-reads-populated.json>).
O teste usa engine, preflight, despachante do App e ações de leitura reais sobre
SQLite temporário. O App não é construído com sua GUI; serviços externos são
substituídos por fixtures. O teste verifica conteúdo literal e nenhuma chamada ao
LLM. **Não mede microfone, STT, TTS, renderização ou latência percebida na Central**.
Não é comparável diretamente a uma resposta completa por voz. Repetições anteriores
variaram; estes números são uma amostra local, não um SLA.

### GUI real, sem inferência: oito consultas aprovadas

O novo [benchmark de GUI](<tools/benchmark_gui_reads.py>) abre o App com Tk real,
mas janela oculta, e aciona o botão de envio oito vezes: quatro leituras, duas
passagens. Percorre `App.send`, runtime, construção do pipeline, engine, política,
ações SQLite temporárias, polling e conteúdo efetivo do widget de chat.

- Última revalidação: oito respostas entre **114,1 e 374,8 ms**, todas abaixo do
  critério de 1 s. Uma execução anterior ficou entre 87,5 e 119,1 ms; a variação
  reforça que isso é uma medição local, não um SLA.
- Zero chamadas ao modelo e ao STT; conteúdo literal e proveniência conferidos.
- Botão Stop, fechamento do App, término do worker/supervisor e remoção dos bancos
  temporários verificados; zero callbacks Tk restantes e zero eventos negados.
- Última preparação até pronta: 3,112 s; execução total: 5,611 s. **Startup não está
  homologado:** os provedores de modelo/STT são substitutos que proíbem inferência.

Fonte: [relatório da GUI](<reports/speed/gui-personal-reads.json>). Serviços periféricos
(tray, hotkeys, captura, agendadores e lançamento nativo/browser) são isolados e
explicitados no relatório. Os loaders reais de aparência/voz são redirecionados
para diretórios temporários. Não valida layout visível, Electron, modelo real ou
áudio físico. A auditoria é de eventos Python, não uma sandbox de rede do Windows.

### Voz sintética real: critério reprovado, configuração preservada

O [benchmark de voz](<tools/benchmark_voice_reads.py>) usa Piper para gerar quatro
áudios limpos, Whisper base local CPU/int8/2 threads para transcrevê-los, depois o
engine/despachante/SQLite reais e Piper para a resposta. Não usa microfone, alto-falante,
GUI, nuvem ou inferência LLM. Uma tentativa de cair no LLM é registrada como falha,
não como sucesso do atalho. O tempo começa após preparar/ler o áudio de entrada.

Comparação pareada com os **mesmos hashes SHA-256 dos quatro WAVs**:

| Decodificação | Comandos corretos | STT por áudio | Primeira resposta WAV | Critério <5 s + acerto |
|---|---:|---|---|---|
| Beam 5, VAD ligado, padrão ensaiado | 1/4 | 3,504–5,440 s | 6,836 s para ideias; demais não concluíram sem LLM | FAIL |
| Beam 1, VAD desligado, candidato | 0/4 | 3,268–4,958 s | Nenhuma resposta pelo atalho | FAIL |

Fontes: [padrão pareado](<reports/speed/voice-paired-default.json>) e
[candidato pareado](<reports/speed/voice-paired-fast.json>). A amostra é pequena e a
ordem não foi randomizada; não demonstra causalmente ganho de beam/VAD. Houve erros
como “Mostre meus lembretes ativos” → “Mostrem os limites ativos” e “rotinas” →
“oceanas”. O reconhecimento estrito recusou esses pedidos: não se adicionou fuzzy
matching para ocultar erro semântico. Nenhum desses ajustes foi aplicado ao perfil.

Ensaio adicional com frases `Liste minhas tarefas`, `Liste meus lembretes`,
`Liste minhas ideias` e `Liste minhas rotinas`, beam 5/VAD ligado, no mesmo snapshot
Whisper base. Os quatro WAVs foram reutilizados com hashes idênticos entre as passagens:

| Threads CPU | Comandos corretos | STT por áudio | Critério funcional + latência |
|---|---:|---|---|
| 2 | 0/4 | 4,273–5,426 s | FAIL |
| 4 | 0/4 | 2,285–3,430 s | FAIL |

Fontes: [Liste com duas threads](<reports/speed/voice-liste-threads2.json>) e
[Liste com quatro threads](<reports/speed/voice-liste-threads4.json>). Houve transcrições
como “Estima em estarefas” e “Estima os limpeitos”. A menor latência observada com
quatro threads não corrige a qualidade; a ordem fixa e apenas quatro amostras não
isolam causalmente o efeito das threads. Não se aplicou essa configuração ao App.
Na rodada anterior somente o Whisper base estava no cache. Nesta continuação foi
baixado o **Whisper small público**, sem token, para o cache de benchmark ignorado
pelo Git (snapshot `536b0662742c02347bc0e980a01041f333bce120`). O cache padrão do
usuário recusou criação com WinError 5; não se alteraram suas permissões. O download
foi concluído em um diretório do benchmark, sem instalar pacotes nem mudar o perfil.

Com os **mesmos quatro hashes WAV** acima, small CPU/int8/4 threads, beam 5/VAD ligado:
**0/4 comandos corretos**, STT **10,100–14,959 s** e startup dos provedores **24,108 s**.
Fonte: [Whisper small, quatro threads](<reports/speed/voice-liste-small-threads4.json>).
Também reprovado: não se selecionou esse modelo maior. A comparação sequencial de
quatro áudios não mede confiabilidade geral nem isola aquecimento/carga do computador.

O benchmark agora aceita `--command-set mostre|liste` e `--cpu-threads 1..8`, sem
mudar padrões do aplicativo. Para reutilizar áudios, exige um manifesto dos comandos
e hashes por WAV. O manifesto novo também registra versão do Piper, voz, SHA-256
do ONNX/config e parâmetros de síntese (escalas, normalização, volume, speaker e
sample rate do modelo). Recusa comandos/configuração divergentes, WAVs alterados,
WAV previamente registrado mas ausente e cache legado sem proveniência de síntese.
Os relatórios antigos preservam a comparação válida dos mesmos bytes, mas não
comprovam retrospectivamente a configuração geradora. Use novos diretórios para
regenerar o cache legado; não crie manifestos retrospectivos com valores presumidos.

Uma regeneração independente com manifesto completo, base CPU4/beam5/VAD ligado,
acertou **1/4** comandos; somente rotinas retornou primeira resposta WAV em **4,150 s**.
Os outros três pedidos caíram na proibição de inferência do ensaio. STT variou de
**2,498 a 4,709 s**; o conjunto continua **FAIL**. Esses WAVs são novos e não devem
ser tratados como a mesma amostra do comparativo small/base acima. Fonte:
[regeneração com proveniência completa](<reports/speed/voice-liste-provenance-v2.json>).

A revisão do caminho exercitado confirmou WAV Piper 22.050 Hz e resampling pelo
decoder faster-whisper para 16.000 Hz; não demonstrou erro de sample rate que
explique essas transcrições. Encontrou separadamente que o campo configurável
`sample_rate` do provider Piper não é aplicado (a saída segue a voz). Isso não
altera o ensaio com a taxa nativa 22.050 Hz e não foi corrigido silenciosamente
como suposta otimização de velocidade.

A resposta WAV recebida pelo callback não comprova reprodução no alto-falante.
Voz sintética limpa, da mesma voz de TTS, também não comprova acurácia com sotaques,
ruído ou microfone. O critério de voz e a homologação geral continuam abertos.

### Modelos: nenhum candidato aprovado para o inventário completo

| Candidato e contexto | Texto simples | Uma ferramenta | 48 ferramentas |
|---|---|---|---|
| Qwen2.5 7B, 4.096 | Timeout 90,036 s | Timeout 90,013 s | Timeout 90,015 s |
| Qwen2.5 1.5B, 4.096, duas passagens | 66,723 / 23,678 s | 24,014 / 22,227 s; chamada válida | Timeout 90,016 s; depois 6,304 s com resposta incorreta e sem chamada |
| Qwen2.5 3B, 8.192 | Timeout 120,031 s | 76,428 s; chamada válida | Timeout 120,007 s |
| Qwen2.5 1.5B, 8.192, 4 threads, compacto + identidade | Não ensaiado | Não ensaiado | Timeout 150,019 s |
| Qwen2.5 1.5B, 4.096, 8 threads, compacto + identidade | 47,755 / 0,763 s; duas respostas OK | Não ensaiado | Não ensaiado |
| Qwen2.5 1.5B, 16.384, 8 threads, compacto + identidade | Não ensaiado | Não ensaiado | Timeout 240,044 s; depois 30,597 s com argumento inventado: REPROVADO |
| Qwen2.5 3B, 16.384, 8 threads, prompt normal + identidade | Não ensaiado | Não ensaiado | Timeouts 180,066 / 180,017 s; nenhum resultado recebido |

Fontes: [7B](<reports/speed/baseline.json>),
[1.5B](<reports/speed/small-15b.json>),
[3B](<reports/speed/medium-3b.json>),
[compacto com identidade](<reports/speed/compact-full-1.5b.json>),
[texto com 8 threads](<reports/speed/compact-text-threads8.json>) e
[inventário completo, contexto 16K e 8 threads](<reports/speed/full-threads8-ctx16k.json>) e
[3B, prompt normal, identidade, contexto 16K e 8 threads](<reports/speed/full-3b-ctx16k-threads8.json>).

Na rodada seguinte, o benchmark ganhou quatro tarefas com oráculos exatos:
aritmética (`42`), extração JSON, consulta de ideias sem filtros e lembretes ativos.
Todas mantêm o inventário completo; não despacham ferramentas. O limite foi definido
antes da execução: **acerto e menos de 30 s por requisição**, incluindo carga e
avaliação do prompt — não é SLA de um turno com execução e resposta final.

O ensaio 1.5B/16K/8 threads, prompt normal + identidade, expirou na **primeira tarefa
aritmética em 120,061 s**. Fonte: [tarefas variadas, execução interrompida](<reports/speed/varied-full-1.5b-ctx16k-threads8.json>).
As demais tarefas e repetições **não foram executadas**; não se atribui resultado de
qualidade a elas. O benchmark agora grava `pass_threshold`, limite e resultado
agregado, e para após o primeiro timeout. Isso evita colocar novas requisições na
fila de um worker que pode continuar ativo, mas não mata nem confirma término do
trabalho nativo. O ensaio 3B acima ainda é anterior a essa proteção: a segunda
passagem pode ter sofrido interferência do trabalho da primeira.

### Experimento isolado: schemas sob demanda

Foi criado um experimento **fora do engine e da interface** para não enviar os 48
schemas completos na primeira requisição. Ele mantém o prompt normal, a identidade,
os nomes das 48 ferramentas e suas restrições; inicialmente expõe apenas
`discover_tool_schemas`. A descoberta só seleciona schemas declarados para a próxima
requisição: não executa ferramentas, não concede autorização nem altera o perfil.

No ensaio Qwen2.5 1.5B/8.192 tokens/8 threads, a primeira requisição de aritmética
caiu de **34.155 para 12.925 caracteres de payload** (redução de cerca de 62,2%).
Mesmo assim, expirou em **90,069 s**. As consultas de ideias e lembretes planejadas
não foram executadas após esse timeout. Fonte: [descoberta experimental](<reports/speed/progressive-tools-1.5b.json>).
Isso prova redução do payload serializado, **não ganho de latência, qualidade ou
retenção integral do contexto**. Não foi feita integração em produção.

#### Pedidos distintos com o mesmo prefixo

Uma rodada adicional manteve Qwen2.5 1.5B/8.192 tokens/8 threads e elevou o timeout
HTTP para 180 s, sem elevar o alvo de aprovação de 30 s. O Ollama não tinha modelo
residente no início; os quatro pedidos foram sequenciais, com prompt comum, mas
entradas diferentes. Fonte: [pedidos distintos com prefixo comum](<reports/speed/progressive-distinct-prefix-1.5b.json>).

| Pedido | Tempo total | Qualidade | Alvo <30 s com acerto |
|---|---:|---|---|
| Aritmética | 125,320 s | Resposta `42` correta | FAIL |
| Extração JSON | 5,919 s | JSON Aurora correto | PASS isolado |
| Ideias | 10,232 s | Pediu título desnecessário; não consultou | FAIL |
| Lembretes | 26,533 s | Resposta incompleta/limitada | FAIL |

A avaliação do prompt caiu de **115,966 s** no primeiro pedido para **3,395 s** na
extração e **1,278 s** em ideias, conforme métricas do servidor. Isso é compatível
com reutilização do prefixo entre entradas distintas; não isola causalmente cache,
carga, nem comprova retenção de todas as políticas. O único PASS de latência/qualidade
foi a extração: **o conjunto continua reprovado** e nenhuma descoberta de schema
bem-sucedida foi demonstrada. A primeira resposta permanece lenta.

O relatório original não preservou os contadores da resposta incompleta de lembretes,
pois o benchmark rejeitava o término antes de copiá-los. O instrumento foi corrigido
para registrar métricas e mensagem incompleta **sem decodificar, selecionar schema ou
contar sucesso**. Não foram inventados contadores para completar esse relatório.

Uma repetição separada, sem descarregar o modelo, confirmou o limite funcional:
aritmética **3,770 s** e extração **7,243 s**, ambas corretas; ideias **12,951 s**,
novamente pedindo título sem chamar ferramenta; lembretes **29,814 s**, com
`done_reason=length` e **96 tokens**. A mensagem parcial de lembretes pede data/gatilho
que não são necessários para a consulta solicitada. Portanto, aumentar o limite de
saída não foi adotado como suposta correção: não há evidência de descoberta correta
interrompida. Fonte: [repetição com métricas incompletas preservadas](<reports/speed/progressive-distinct-prefix-repeat-1.5b.json>).
Os dois casos sem ferramenta passaram quentes, mas os dois casos de ferramentas
falharam nas duas passagens; **nenhuma aprovação global ou integração em produção**.
Essas duas passagens não são uma amostra estatística nem medem conversa com histórico,
startup completo, execução/resposta final ou voz.

O mesmo protocolo foi ensaiado com **Qwen2.5 3B/8.192 tokens/8 threads**, timeout
HTTP de 180 s e alvo inalterado de 30 s. A primeira aritmética terminou em
**ReadTimeout aos 180,037 s**; extração, ideias e lembretes foram omitidos após o erro,
sem retry. Fonte: [3B com descoberta e pedidos distintos](<reports/speed/progressive-distinct-prefix-3b.json>).
O 1.5B estava residente antes de selecionar o 3B; não se trata de comparação controlada
de partida fria. O resultado não aprova o 3B nem mede sua qualidade nos casos omitidos.

#### Compatibilidade dos schemas no transporte

A revisão estática encontrou um defeito independente de latência: declarações no
vocabulário Gemini usam tipos como `OBJECT`, `STRING` e `ARRAY`, mas o converter
para OpenAI/Ollama e Anthropic os copiava sem normalizar para JSON Schema
(`object`, `string`, `array`). O inventário é misto: algumas ferramentas já usam
minúsculas. Os ensaios anteriores foram feitos com esse transporte legado; **não
foram reescritos nem tratados como demonstração causal do defeito**.

A correção normaliza somente tipos reconhecidos em nós de schema na fronteira do
provider, com cópias independentes. Mantém nomes, descrições, limites, propriedades,
`required`, `additionalProperties` e valores literais de `enum`/`default`/`const`.
Não muda o inventário congelado do host, sua validação, permissões ou o formato
Gemini. O guard do experimento compara agora o schema canônico de transporte;
continua recusando perda ou alteração de restrições e ordem. Novos relatórios desse
experimento registram `wire_schema_format=json-schema-lowercase-types-v1`.

A correção de tipos, isoladamente, não prova ganho de velocidade ou acerto. O
modelo/contexto pessoal continua inalterado e a homologação geral permanece aberta.

#### Reavaliação com tipos canônicos, começando pelas consultas

Os ensaios seguintes usaram o transporte corrigido, CPU/8 threads, temperatura 0,
96 tokens de saída e alvo prévio de **acerto em menos de 30 s por caso**. Não houve
execução de ferramentas nem mudança de perfil. O primeiro ensaio começou com o
Ollama sem modelo residente; os pedidos seguintes do mesmo ensaio reutilizam o
processo/contexto. São observações individuais, não comparação causal com o legado.

| Configuração | Pedido | Total observado | Resultado |
|---|---|---:|---|
| 1.5B/8.192, descoberta | Ideias | 117,328 s | Pediu nome de conta desnecessário, sem ferramenta: FAIL |
| 1.5B/8.192, descoberta | Lembretes | 9,258 s | Pediu data desnecessária, sem ferramenta: FAIL |
| 1.5B/8.192, descoberta | Aritmética | 2,535 s | `42`, correto: PASS deste caso |
| 1.5B/8.192, descoberta | Extração | 4,747 s | JSON Aurora correto: PASS deste caso |
| 1.5B/16.384, 48 schemas diretos | Ideias | 180,018 s | ReadTimeout: FAIL; outros três casos não executados |
| 3B/8.192, descoberta | Ideias | 180,052 s | ReadTimeout: FAIL; outros três casos omitidos |

Fontes: [1.5B com descoberta e tipos canônicos](<reports/speed/progressive-canonical-tools-first-1.5b.json>),
[1.5B com inventário completo canônico](<reports/speed/full-canonical-tools-first-1.5b.json>) e
[3B com descoberta e tipos canônicos](<reports/speed/progressive-canonical-tools-first-3b.json>).
No 1.5B com descoberta, todos os quatro casos foram tentados: **2/4 acertaram**,
mas **nenhuma das duas consultas descobriu/chamou a ferramenta**. O primeiro
processamento de prompt consumiu 104,736 s; o carregamento, 2,967 s, segundo o
servidor. A velocidade de texto quente não resolveu o erro funcional.

O ensaio direto 1.5B foi iniciado antes da inclusão do marcador de formato no
benchmark completo; por isso seu JSON não contém `wire_schema_format`. Ele usou
o serializer corrigido do commit `0a52f5e`; o relatório não foi reescrito para
acrescentar o campo. Novas execuções do benchmark completo passam a registrá-lo.
O ensaio 3B foi feito separadamente após a retomada, com `/api/ps` vazio, e não
ao lado de outra inferência nossa. O timeout do cliente não mata o worker nativo;
nenhum caso seguinte foi enfileirado após o erro. **Ambos os candidatos continuam
reprovados para promoção**. Não há integração da descoberta no pipeline real nem
prova de latência de turno completo/GUI/voz nestes três relatórios.

#### Candidato alternativo Qwen 3 com `think=false`

O tag local `qwen3:1.7b` foi baixado para um ensaio separado; o servidor o identifica
como **2,0B parâmetros, Q4_K_M**, 1.359.293.444 bytes, digest
`8f68893c685c3ddff2aa3fffce2aa60a30bb2da65ca488b61fff134a4d1730e7`.
Ollama 0.40.16 anuncia capacidades `completion`, `tools` e `thinking`.
Nenhum modelo anterior foi removido e nenhum perfil pessoal foi alterado.

O benchmark experimental ganhou `--thinking default|on|off`: `default` mantém o
payload anterior sem campo `think`; `off` envia literalmente `think=false` em
**todas** as fases da descoberta. A opção não é ligada ao provider/engine da GUI.
O ensaio manteve prompt normal completo, identidade, catálogo das 48 ferramentas,
CPU/8 threads, contexto 8.192, temperatura 0, saída máxima 96 tokens, até três
requisições e alvo de acerto em menos de 30 s. Enviar o campo não comprova que o
servidor o respeitou internamente; não foi feita comparação pareada com `think=true`.

| Pedido | Tempo do caso | Resultado observado pelo decoder/oráculo |
|---|---:|---|
| Ideias | 129,892 s | Sem texto público/chamada decodificados: FAIL |
| Lembretes | 11,272 s | Sem texto público/chamada decodificados: FAIL |
| Aritmética | 7,723 s | `17 + 25 = 42.` em vez de somente `42`: FAIL do formato exato |
| Extração | 17,404 s | Sem texto público/chamada decodificados: FAIL |

Fonte: [Qwen 3 com raciocínio desativado no pedido](<reports/speed/progressive-qwen3-17b-thinking-off.json>).
**0/4 casos passaram**; não houve descoberta bem-sucedida ou execução de ferramenta.
O cálculo tem valor matemático correto, mas não cumpre a instrução de formato já
fixada no oráculo. Os três resultados vazios descrevem a saída do decoder, não
provam ausência de conteúdo bruto do servidor: o relatório não armazena esse bruto.
O primeiro pedido levou 113,189 s no processamento de prompt e 7,927 s no carregamento,
segundo métricas do servidor; os seguintes reutilizaram estado/contexto. Amostra única,
não SLA nem comparação causal. **Candidato reprovado, sem promoção**.

#### Diagnóstico Qwen 3: uma ferramenta versus inventário completo

Para verificar se o caminho mínimo consegue receber/decodificar uma chamada,
foi feito um ensaio separado com **somente o schema real de `listar_tarefas`**.
Isso é redução explícita de escopo do **benchmark**, não filtragem do inventário
em produção. `think=false`, CPU/8 threads, temperatura 0, máximo 96 tokens e alvo
prévio de 30 s foram mantidos. O caso focado usou prompt normal, sem identidade
adicional, contexto 4.096 e duas entradas idênticas. O caso completo usou identidade,
48 schemas e contexto 16.384; portanto não é comparação controlada de um único fator.

| Ensaio | Tempo | Decisão | Alvo de acerto em menos de 30 s |
|---|---:|---|---|
| Uma ferramenta, primeira entrada | 71,373 s | `listar_tarefas`, pendentes/todas, válido | FAIL por latência |
| Uma ferramenta, repetição idêntica | 10,201 s | Mesma chamada válida | PASS apenas desta amostra |
| 48 ferramentas + identidade | 180,025 s | ReadTimeout, sem resposta observada | FAIL |

Fontes: [Qwen 3 focado com diagnóstico estrutural](<reports/speed/focused-qwen3-17b-shape.json>) e
[Qwen 3 com 48 ferramentas e diagnóstico](<reports/speed/full-qwen3-17b-shape.json>).
As duas respostas focadas tinham `content` vazio, mas **uma chamada estruturada bruta**,
que o decoder recebeu corretamente. `thinking` não estava presente como string.
A primeira consumiu 55,446 s de avaliação do prompt, 10,012 s de geração e 4,421 s de
carregamento; a repetição consumiu 0,299 s de prompt e 9,392 s de geração. Essa
repetição exata evidencia estado quente/cache, não velocidade geral abaixo de 30 s.
O conjunto focado como um todo está **reprovado**, pois a primeira amostra falhou.
O ensaio completo foi sequencial e parou no timeout, sem retry/enfileiramento seguinte.

Esse diagnóstico afasta uma falha universal de transporte/decoder de chamadas para
essa versão/modelo, mas não explica a descoberta vazia anterior nem prova domínio de
48 ferramentas. Os relatórios anteriores não foram modificados. Novas respostas
registram apenas tipos, comprimentos, quantidade de chamadas e presença de tags de
raciocínio em `response_shape`; não registram o texto do campo `thinking`. Respostas
incompletas passam a guardar `incomplete_message_shape`, **não a mensagem bruta**.
Os testes cobrem a ausência de texto privado nos diagnósticos/relatórios incompletos.
Nenhum pensamento privado foi promovido a resposta pública para fazer o oráculo passar.
Nenhuma ação foi executada ou configuração pessoal/engine alterada. **Sem promoção**.

#### Contexto solicitado versus contexto observado no servidor

Foi acrescentado `--observe-context` ao benchmark direto. Após uma resposta HTTP,
consulta `/api/ps` somente para o modelo ensaiado e registra contexto numérico;
metadados de outros modelos/caminhos não entram no relatório. A consulta é opcional,
tem timeout de 5 s e não muda schemas, prompt, permissões ou oráculo. Falha no
diagnóstico não causa retry nem reprova uma resposta correta. Seu tempo é separado
em `context_observation_seconds`; `seconds` mede até a resposta JSON do modelo,
sem incluir essa consulta auxiliar. Não é latência de execução/resposta final da GUI.

No [ensaio com tempos separados](<reports/speed/focused-qwen3-runtime-context-separated.json>),
Qwen 3 1.7B, CPU/8 threads, `think=false`, uma ferramenta e contexto solicitado 4.096:

- Servidor informou **4.096 tokens de contexto**, igual ao pedido.
- Prompt processado: **1.529 tokens**; saída: **32 tokens**, limite solicitado 96.
- Diferença aritmética entre contexto e prompt processado: **2.567 tokens**.
- Decisão `listar_tarefas` válida, mas **62,284 s**, portanto FAIL no alvo de 30 s.
- Consulta auxiliar de contexto: **0,088497 s**, fora desses 62,284 s.
- Avaliação do prompt: 47,923 s; geração: 7,771 s; carregamento: 6,162 s.

O [primeiro ensaio exploratório](<reports/speed/focused-qwen3-runtime-context.json>)
registrou 61,535 s e os mesmos números de contexto/prompt, mas seu tempo ainda incluía
a consulta auxiliar; foi preservado sem alteração, não reclassificado retroativamente.
Os relatórios informam tempo de carregamento em ambos os casos; isso não isola
estado do cache/carga nem constitui uma nova configuração aprovada.

**Limite importante:** `prompt_eval_count` descreve o prompt processado, que pode já
ter sido truncado pelo servidor. Mesmo com contagem abaixo do limite e contexto do
runtime igual ao solicitado, a retenção integral da entrada continua **desconhecida**.
O diagnóstico marca `input_retention=unknown` e `truncation_proven=false` (ausência de
prova, não garantia de ausência). Saturação ou soma prompt+limite de saída acima do
contexto são sinais de pressão, não prova isolada de qual trecho foi perdido.
O caso antigo de 48 ferramentas/4.096 com 2.050 tokens processados não demonstra
que todas as instruções/schemas couberam; tampouco prova sozinho truncamento.
Não foi cortada nenhuma política para tentar obter PASS. Nenhum perfil foi aplicado.

#### Aquecer o prefixo completo: custo separado e erro de filtro impedem promoção

O aquecimento atual do provedor faz uma requisição `Hello` com cinco tokens; isso
não prepara o prompt e os schemas reais. Foi acrescentado **somente ao benchmark**
`--prime-prefix`, desativado por padrão: conserva mensagens de sistema, identidade,
schemas das 48 ferramentas e recursos; troca apenas a entrada sintética por uma
mensagem de preparação e limita a geração a um token. A resposta é descartada sem
interpretar chamadas, obter recibos ou executar ferramentas. Um término por limite
é esperado **apenas nessa preparação**, nunca aceito como resposta completa da tarefa.

Critérios definidos antes da execução: preparação em menos de **180 s** e cada
pedido distinto correto em menos de **30 s**. O relatório agregado exige ambos,
todos os casos planejados e todos os modelos. Falha/incompletude na preparação
impede os pedidos seguintes, sem retry. Uma preparação concluída mas lenta permite
medir as decisões, porém continua reprovando o agregado; seu custo não desaparece.

No [ensaio com prefixo completo preparado](<reports/speed/full-prefix-prepared-1.5b.json>),
Qwen 2.5 1.5B, CPU/8 threads, contexto 16.384, temperatura 0, prompt normal com
identidade e 48 schemas, a preparação custou **275,418 s**: 7.681 tokens processados,
267,223 s de avaliação do prompt e 7,970 s de carga. Critério de partida FAIL.
Depois, sem reutilizar a entrada da preparação:

| Caso distinto | HTTP | Qualidade e alvo de 30 s |
|---|---:|---|
| Ideias | 8,364 s | `listar_ideias {}`: PASS |
| Lembretes ativos | 10,353 s | `apenas_ativos=false`: FAIL, filtro contrário ao pedido |
| Aritmética | 4,077 s | `42`: PASS |
| Extração | 8,903 s | JSON Aurora: PASS |

**Agregado FAIL: preparação lenta e somente 3/4 decisões corretas.** A avaliação do
prompt nos quatro pedidos foi de 2,020 a 5,953 s, consistente com reaproveitamento
parcial de prefixo, mas não houve controle pareado para atribuição causal. Os pedidos
não acumulam histórico: não é uma conversa, nem mede execução de ferramenta, resposta
final, GUI, voz ou manutenção do cache após outra sessão. Contagens de tokens não
provam retenção de entrada. Não foi aquecido nenhum contexto pessoal. Não foi mudado
o aquecimento real, o perfil pessoal nem o critério de qualidade para aceitar o erro.
Validação desta rodada: **76 contratos offline PASS em 3,403 s**, com ResourceWarning
como erro; 32 links, evidência original, guarda de 285 fontes e diff check PASS.
Os contratos verificam políticas/schemas/recursos idênticos, descarte de conteúdo,
partida lenta reprovando o agregado e parada após preparação de resultado incerto.

#### Filtros opostos: rapidez sem seleção correta não aprova um candidato

Foram acrescentados três casos ao benchmark direto: todos os lembretes, tarefas
pendentes e tarefas concluídas. Junto com o caso anterior de lembretes ativos,
formam dois pares contrastivos. O oráculo considera os defaults reais: omitir
`apenas_ativos` significa ativos; omitir `status` significa pendentes. Portanto,
uma resposta constante não pode aprovar os dois lados de um par. Tipos inválidos,
argumentos inventados, filtros extras e ferramentas diferentes continuam FAIL.
Nenhum default ou schema do aplicativo foi alterado.

No [ensaio contrastivo com preparação separada](<reports/speed/contrastive-filters-prepared-1.5b.json>),
o Ollama **já estava sem modelo residente** antes de iniciar. Houve uma nova
preparação de **273,084 s**, reprovada no limite de 180 s; não foi tratada como
reaproveitamento da sessão anterior. Qwen 2.5 1.5B, CPU/8 threads, contexto 16.384,
48 schemas, prompt normal com identidade, temperatura 0, máximo 96 tokens por decisão:

| Pedido de leitura | HTTP | Decisão do modelo | Resultado |
|---|---:|---|---|
| Lembretes ativos | 9,855 s | `listar_lembretes {"apenas_ativos":false}` | FAIL: inclui passados |
| Todos os lembretes | 10,554 s | `listar_lembretes {"apenas_ativos":false}` | PASS |
| Tarefas pendentes | 8,556 s | `listar_tarefas {}` | PASS pelo default real |
| Tarefas concluídas | 8,682 s | `concluir_tarefa {"id":"todos"}` | FAIL: propõe alteração em vez de consulta |

**Agregado FAIL, somente 2/4 decisões corretas.** Nenhuma ferramenta foi despachada:
o último resultado é uma proposta incorreta de escrita, não uma escrita executada
nem demonstração de bypass do host. O benchmark não chama a SessionPolicy real para
executar essa proposta. O perfil pessoal, o runtime, as confirmações e o roteamento
normal permaneceram intactos. Esses ensaios são sintéticos, independentes e sem
histórico entre pedidos; não homologam fluxo completo, voz ou retenção do contexto.
A qualidade foi avaliada sem relaxar o pedido para aceitar a saída do candidato.
Validação: **80 contratos offline PASS em 2,447 s**, com ResourceWarning como erro;
33 links, relatório original, guarda de 285 fontes e diff check PASS. Os contratos
incluem defaults opostos, recusa de escrita para pedido de consulta, transporte com
48 schemas idênticos nos quatro casos e agregado reprovado se um filtro estiver errado.

#### Catálogo completo com descrições: hipótese testada, sem promoção

O seletor experimental original oferecia os 48 nomes, mas não suas descrições antes
da descoberta. Foi acrescentada a opção **somente no benchmark**
`--catalog descriptions`: acrescenta nome e descrição literais de **todas** as
ferramentas, sem resumo, filtragem ou parâmetros genéricos. O padrão continua
`names`, preservando o experimento anterior. O prompt completo e a identidade
continuam presentes. Metadados não são ordens nem permissões; continua obrigatório
selecionar o schema antes de uma decisão de chamada. Isso não integra o protocolo
à SessionPolicy/GUI nem concede autorização de execução.

No [ensaio com catálogo descritivo 1.5B](<reports/speed/progressive-descriptive-catalog-1.5b.json>),
CPU/8 threads, contexto 8.192, temperatura 0, máximo 96 tokens, catálogo de 48
ferramentas e alvo de acerto em menos de 30 s, o primeiro caso **Ideias** terminou
em **ReadTimeout após 180,022 s** (180,020 s na requisição). Os três casos restantes
(lembretes, aritmética e extração) **não foram executados**. O payload experimental
teve 21.943 caracteres, contra referência de 34.154 com os schemas completos; essa
contagem não prova retenção, menor custo de tokens ou ganho de latência. Não houve
resposta para avaliar seleção, descoberta ou chamada. Relatório agregado FAIL.

O Ollama estava sem modelo residente na verificação anterior ao ensaio; não foi
feita comparação pareada de cache/carga. O timeout do cliente não encerra o worker
nativo, e nenhum caso seguinte foi enfileirado. **Candidato reprovado, opção não
ativada em produção e nenhum perfil alterado.** Esse resultado não prova que as
falhas anteriores eram causadas pela ausência de descrições.

O protótipo permite no máximo oito schemas selecionados cumulativamente e três
requisições por caso. Portanto, não comprova fluxos que dependam de mais ferramentas,
execução/resposta final, histórico entre turnos ou transporte remoto. Recusa seleção
inválida, repetida, desconhecida, lote misto e chamada de ferramenta não exposta;
confere também se o serializer perdeu nomes, descrições ou parâmetros, inclusive
ordem, por truncamento ou alteração silenciosa. Os schemas originais não são
substituídos por parâmetros genéricos. O relatório mede o total do caso, incluindo
gerações extras de descoberta, contra o alvo de 30 s. O `--timeout` é de inatividade
HTTP **por requisição**, não prazo global de um turno; até três requisições podem
custar mais que esse valor. O ensaio original de 90 s fez só uma requisição e não
recebeu resposta: não mediu qualidade da seleção nem latência das fases seguintes.

A revisão do benchmark também endureceu a parada: um erro de transporte ambíguo,
não apenas timeout, interrompe os casos seguintes sem retry. Os novos relatórios
explicitam limites, casos tentados e casos omitidos. O relatório observado foi
preservado no formato original; não recebeu medições retrospectivas. Os contratos
validam o protocolo e o serializer com respostas falsas, não SessionPolicy,
cancelamento, aprovação, taint nem correspondência OpenAI de IDs. `tools_dispatched=0`
é uma descrição do caminho sem executor, não uma medição de efeitos por spy.

Uma revisão de arquitetura identificou que qualquer integração futura deve preservar
**todo o inventário congelado no SessionPolicy**, as aprovações e o contexto/taint
original. A seleção interna não pode chegar ao executor nem renovar quotas; seleção
de schema não é permissão. Essas garantias de integração ainda não foram homologadas.
O experimento usa somente serviços/bancos temporários e HTTP loopback sem dispatch;
não usa dados pessoais, microfone, áudio, nuvem nem modifica configurações do usuário.

Esses ensaios medem decisão HTTP sintética, não a execução da ferramenta e a resposta
final. Uma chamada correta com uma ferramenta não comprova domínio de todas as
capacidades. A resposta de 6,304 s foi **reprovada**, não contada como ganho: o modelo
pediu um ID de usuário em vez de consultar tarefas. Não se deve selecionar 1.5B como
substituto global com base nesse tempo.

Limites de comparação: amostras pequenas; estado quente/cache e carga variáveis;
timeout do cliente não encerra necessariamente o worker do Ollama. Os primeiros
ensaios não incluíam a identidade adicional do host, logo tinham menos contexto que
a sessão completa. Os ensaios rotulados `compacto + identidade` incluem ambos.
Os novos ensaios `prompt normal + identidade` também incluem ambos.
O contraste 47,755 / 0,763 s repete exatamente a mesma entrada: evidencia efeito
forte de estado quente/cache, **não** respostas gerais abaixo de 1 segundo. Não
isola a contribuição de 8 threads.

O benchmark antigo aceitava qualquer argumento permitido pelo schema legado.
Na repetição de 30,597 s, `listar_tarefas` veio com `apenas_ativos=false`, propriedade
não declarada nessa ferramenta. O executor legado ignora esse campo, mas isso não
é uma decisão correta do modelo. O critério foi endurecido: rejeita argumentos
inventados e filtros diferentes de tarefas pendentes sem restrição. Relatórios
receberam `quality_revision=2` e preservam `legacy_quality_pass`; esse falso positivo
agora está reprovado, sem alterar a política de execução do host.

O inventário completo tem cerca de 31–35 mil caracteres de payload, conforme prompt/identidade; não há aqui
certificação de que todo esse contexto foi retido pelo modelo de 4.096 tokens.
Esses dados rejeitam os candidatos no cenário ensaiado, mas não isolam uma única
causa nem substituem um benchmark estatístico controlado.

Os modelos 1.5B e 3B foram baixados para o Ollama para os testes. O 7B não foi removido.
Nenhum deles foi aplicado ao perfil pessoal por este trabalho.

## Validação de código

- Observabilidade de contexto: **70 contratos offline PASS em 2,882 s**, com
  ResourceWarning como erro; 30 links, guarda de 285 fontes e diff check PASS.
  Contratos adicionais cobrem diferença entre orçamento
  solicitado/runtime e retenção desconhecida, métricas inválidas (inclusive bool),
  pressão de saída, exclusão de metadados privados, consulta opt-in, erro auxiliar
  sem retry e tempo de diagnóstico separado do tempo HTTP do modelo. O provider e
  as permissões de produção não foram alterados por esse diagnóstico.

- Diagnóstico estrutural: **64 contratos offline PASS em 2,067 s**, com
  ResourceWarning como erro; guarda de 285 fontes e diff check PASS. Inclui validação
  de `think=false` no benchmark direto, omissão no padrão e diagnóstico por contagens
  sem texto privado. Mensagens incompletas com campo `thinking` de teste não vazam
  esse conteúdo no relatório. Esta mudança de formato não reescreve arquivos antigos.

- Candidato alternativo: **63 contratos offline PASS em 5,127 s**, com
  ResourceWarning como erro. A opção experimental de raciocínio valida tipo estrito,
  omite o campo no padrão, mantém `false` sem conversão indevida e o transporta em
  todas as fases, sem alterar inventário, prompt de segurança ou recursos. O contrato
  da CLI verifica também o marcador no relatório e no pedido. Não comprova respeito
  ao campo pelo servidor nem integração na GUI. Os resultados reais acima usaram essa
  opção sem alterar provider ou perfil de produção.

- Reavaliação canônica: **62 contratos offline PASS em 3,510 s**, com
  ResourceWarning tratado como erro. Guarda de 285 fontes e diff check PASS.
  Incluem três novos contratos sobre as **48 declarações reais** via serializer
  Ollama nativo/compatível e converter Anthropic: nomes, descrições, árvores de
  parâmetros, limites e valores literais preservados, sem aliases mutáveis entre
  destinos ou alteração da SessionPolicy congelada. Fixture `App.__new__`, HOME e
  bancos temporários; construção real de App, HTTP e JSON ambiente são recusados.
  Isso não prova aceitação por servidor nem conversão completa do dialeto Gemini.
  O benchmark completo agora também recusa `done=false`/`done_reason=length` antes
  de decodificar, retém os contadores e não conta texto parcial como acerto. Erro
  ambíguo de transporte interrompe os pedidos seguintes, como já fazia a descoberta.
  Esses guardas têm respostas falsas em testes; não houve novo ensaio real após
  adicioná-los. Os relatórios canônicos desta rodada foram preservados sem backfill.

- Correção de fronteira dos schemas: **130 contratos offline PASS em 7,705 s**,
  com ResourceWarning como erro, incluindo cinco novos testes de conversão e o
  payload real do serializer nativo/compatível, sem rede/modelo. Mais **236 contratos
  PASS em 22,654 s** no harness (20,980 s no unittest), 0 skips, fontes de produção
  iguais antes/depois. Os conjuntos se sobrepõem. Guarda de 284 fontes e diff check
  PASS; CI configurado para os novos testes, mas não executado remotamente.
  Um assert adicional do marcador `wire_schema_format` foi validado depois no
  subconjunto de conversão/descoberta. Naquela rodada de correção não houve
  inferência pós-fix; os novos ensaios estão separados na reavaliação canônica acima.

- Rodada de prefixo compartilhado: **71 contratos offline PASS em 3,548 s**,
  ResourceWarning como erro, guarda de 283 fontes e diff check PASS. Novo contrato
  garante que resposta incompleta preserva métricas/mensagem, mas não passa pelo
  decoder nem inicia descoberta seguinte. Alterações restritas ao benchmark/teste
  e documentação; perfil, engine e executor de produção não foram alterados.

- Catálogo descritivo opt-in: **72 contratos offline PASS em 3,335 s**, com
  ResourceWarning como erro; 31 links, guarda de 285 fontes e diff check PASS.
  Contratos verificam metadados literais das 48
  ferramentas, ausência de alias/mutação, prompt completo, parâmetros de geração
  preservados e recusa de chamada sem schema exposto. Respostas falsas validam
  somente o protocolo; o ensaio real acima expirou sem resposta.

- Rodada de descoberta experimental: **70 contratos offline PASS em 4,064 s**,
  com ResourceWarning tratado como erro; guarda de 283 fontes e diff check PASS.
  Inclui recusa de schema alterado com mesmo nome, seleção mista/desconhecida,
  esgotamento de descoberta, falha de transporte entre fases e omissão dos casos
  seguintes com cleanup dos bancos/runner. Não comprova integração em produção.
  CI recebeu os contratos offline, mas não foi executado remotamente.

- Rodada de tarefas variadas: **64 testes direcionados PASS em 3,750 s**, guarda de
  281 fontes e diff check aprovados. Inclui oráculos exatos, limite finito/positivo,
  interrupção após timeout, recusa de execução incompleta como PASS e remoção efetiva
  dos bancos temporários/fechamento do runner. Corrigido o cleanup manual da fixture
  `IsolatedAsyncioTestCase`: sem runner, ela registrava erros de cleanup sem propagá-los.
  Os 11 contratos do benchmark também passaram com ResourceWarning tratado como erro.
  Nenhum provider, prompt em produção, perfil pessoal ou executor foi alterado nesta rodada.

- 146 testes de velocidade, benchmark, idioma, perfil, transporte e identidade: PASS em 16,082 s.
- 236 contratos offline de capacidades: PASS, 0 skips, 42,111 s no harness;
  fontes de produção iguais antes/depois.
- Revisão independente do caminho rápido encontrou e motivou a correção do caso
  de recibo grande; não demonstrou desvio adicional de autorização/cancelamento.

- 58 testes da fundação, wrapper nativo e versionamento: PASS em 4,267 s.
- Integração de startup confirma atalhos só no perfil local PT-BR; remoto/outro
  idioma não ativam, e os limites de tokens e temperatura selecionados chegam ao engine.
- Após corrigir a temperatura antes fixada em 0,7: 79 testes direcionados PASS em
  3,518 s; 236 contratos offline novamente PASS em 25,860 s no harness, sem skips
  e com fontes de produção iguais antes/depois. Essa correção preserva a seleção
  do perfil; não é evidência de redução de latência nem um novo ensaio do modelo.

- Rodada GUI/voz: 72 testes direcionados PASS em 13,724 s, incluindo execução Tk
  em processo novo e cinco contratos offline do benchmark de voz. Os dois ensaios
  reais de STT/TTS pareados **falharam no critério funcional/latência**, como acima.
- 236 contratos novamente PASS, 0 skips, 34,935 s no harness (33,643 s no unittest);
  fontes de produção iguais antes/depois. Guarda de versionamento: 281 fontes PASS.

- Proveniência e comparação de threads: 41 testes direcionados PASS em 0,839 s,
  incluindo nove contratos do benchmark de voz (com recusa de manifesto/hash
  divergentes). Nenhum arquivo de produção do App foi alterado nessa rodada.

- Revisão adicional e candidato Whisper small: 44 testes direcionados PASS em
  2,084 s, incluindo 12 contratos de voz (configuração geradora divergente, manifesto
  antigo e WAV registrado ausente). Nova execução de voz validou gravação de
  proveniência completa, mas reprovou o critério funcional 1/4. Sem mudança de
  configuração ou código de produção do App nessa rodada.

Os conjuntos têm testes em comum: **não somar como testes distintos**.
Não representam suíte global, conformidade do LLM, GUI com modelo real ou áudio físico.

## Reproduzir

No PowerShell, na raiz do projeto, com a instalação da etapa 1 preparada:

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_personal_reads.py --populated --output reports/speed/personal-reads-populated.json
.\.venv\Scripts\python.exe -B -m unittest tests.test_speed_policy tests.test_speed_pipeline tests.test_speed_host tests.test_speed_prompts tests.test_speed_benchmark tests.test_local_language_latency tests.test_local_llm tests.test_model_profiles tests.test_runtime_identity -q
.\.venv\Scripts\python.exe -B tools/audit_ai_capabilities.py contracts
```

GUI isolada (processo novo, requer Tk disponível; sem modelo/áudio reais):

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_gui_reads.py
.\.venv\Scripts\python.exe -B -m unittest tests.test_speed_gui_benchmark tests.test_speed_voice_benchmark -q
```

Voz sintética (requer modelos Piper locais e snapshot Whisper já baixado; não baixa
modelos nem aplica configurações). Substitua o caminho de exemplo por seu snapshot:

```powershell
$model = 'C:\cache\faster-whisper-base\snapshot'
.\.venv\Scripts\python.exe -B tools/benchmark_voice_reads.py --stt-model $model --input-dir reports/speed/synthetic-voice-inputs-v3 --output reports/speed/voice-paired-default-v2.json
.\.venv\Scripts\python.exe -B tools/benchmark_voice_reads.py --stt-model $model --input-dir reports/speed/synthetic-voice-inputs-v3 --beam-size 1 --no-vad --output reports/speed/voice-paired-fast-v2.json
.\.venv\Scripts\python.exe -B tools/benchmark_voice_reads.py --stt-model $model --command-set liste --cpu-threads 2 --input-dir reports/speed/voice-liste-provenance-v3 --output reports/speed/voice-liste-threads2.json
.\.venv\Scripts\python.exe -B tools/benchmark_voice_reads.py --stt-model $model --command-set liste --cpu-threads 4 --input-dir reports/speed/voice-liste-provenance-v3 --output reports/speed/voice-liste-threads4.json
```

Exit code 1 nesses ensaios de voz significa critério reprovado (como nos resultados
acima); consulte o relatório para distinguir erros de inicialização. Os WAVs
reutilizados ficam restritos a `reports/speed`. Contratos offline de voz entraram no
CI; a integração Tk foi executada localmente, sem alegar execução do CI remoto.

Ensaio do modelo (Ollama local já iniciado e modelo instalado; não despacha ferramentas):

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_latency.py --models qwen2.5:1.5b --cases full --compact --identity --ctx 8192 --timeout 150 --output reports/speed/compact-full-1.5b.json
.\.venv\Scripts\python.exe -B tools/benchmark_latency.py --models qwen2.5:1.5b --cases arithmetic_full extract_full ideas_full reminders_full --identity --ctx 16384 --threads 8 --repeat 2 --timeout 120 --target-seconds 30 --output reports/speed/varied-full-1.5b-ctx16k-threads8.json
.\.venv\Scripts\python.exe -B tools/benchmark_progressive_tools.py --model qwen2.5:1.5b --ctx 8192 --threads 8 --cases arithmetic_full ideas_full reminders_full --timeout 90 --target-seconds 30 --output reports/speed/progressive-tools-1.5b.json
.\.venv\Scripts\python.exe -B tools/benchmark_progressive_tools.py --model qwen2.5:1.5b --ctx 8192 --threads 8 --cases arithmetic_full extract_full ideas_full reminders_full --timeout 180 --target-seconds 30 --output reports/speed/progressive-distinct-prefix-1.5b.json
.\.venv\Scripts\python.exe -B -W error::ResourceWarning -m unittest tests.test_speed_progressive_benchmark tests.test_provider_schema_conversion -q
```

Os comandos anteriores documentam os parâmetros dos ensaios históricos. O código
atual aplica a normalização de tipos descrita acima; para uma nova medição use um
nome de saída novo (por exemplo, `reports/speed/progressive-canonical-3b.json`), sem
sobrescrever o registro legado. Nenhum comando atual reproduz retroativamente os
bytes do transporte antigo.

Parâmetros da reavaliação com tipos canônicos, com caminhos **novos** para não
sobrescrever os resultados citados (execute um comando por vez, nunca depois de
um timeout enquanto o worker anterior puder continuar):

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_progressive_tools.py --model qwen2.5:1.5b --ctx 8192 --threads 8 --cases ideas_full reminders_full arithmetic_full extract_full --timeout 180 --target-seconds 30 --output reports/speed/progressive-canonical-tools-first-1.5b-rerun.json
.\.venv\Scripts\python.exe -B tools/benchmark_latency.py --models qwen2.5:1.5b --ctx 16384 --threads 8 --identity --cases ideas_full reminders_full arithmetic_full extract_full --repeat 1 --timeout 180 --target-seconds 30 --output reports/speed/full-canonical-tools-first-1.5b-rerun.json
.\.venv\Scripts\python.exe -B tools/benchmark_progressive_tools.py --model qwen2.5:3b --ctx 8192 --threads 8 --cases ideas_full reminders_full arithmetic_full extract_full --timeout 180 --target-seconds 30 --output reports/speed/progressive-canonical-tools-first-3b-rerun.json
.\.venv\Scripts\python.exe -B -W error::ResourceWarning -m unittest tests.test_provider_inventory_wire tests.test_provider_schema_conversion tests.test_speed_benchmark tests.test_speed_progressive_benchmark tests.test_speed_pipeline tests.test_speed_policy -q
```

Reprodução do candidato alternativo (requer `ollama pull qwen3:1.7b`; o download
foi feito somente para medição, não pelo instalador padrão):

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_progressive_tools.py --model qwen3:1.7b --ctx 8192 --threads 8 --thinking off --cases ideas_full reminders_full arithmetic_full extract_full --timeout 180 --target-seconds 30 --output reports/speed/progressive-qwen3-17b-thinking-off-rerun.json
```

Diagnóstico focado versus inventário completo, com saídas novas e execução serial:

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_latency.py --models qwen3:1.7b --cases focused --ctx 4096 --threads 8 --thinking off --repeat 2 --timeout 120 --target-seconds 30 --output reports/speed/focused-qwen3-17b-shape-rerun.json
.\.venv\Scripts\python.exe -B tools/benchmark_latency.py --models qwen3:1.7b --cases full --identity --ctx 16384 --threads 8 --thinking off --repeat 1 --timeout 180 --target-seconds 30 --output reports/speed/full-qwen3-17b-shape-rerun.json
```

Observar o contexto residente depois de uma resposta, sem tratar contagem de tokens
como garantia de entrada integral:

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_latency.py --models qwen3:1.7b --cases focused --ctx 4096 --threads 8 --thinking off --observe-context --repeat 1 --timeout 120 --target-seconds 30 --output reports/speed/focused-qwen3-runtime-context-rerun.json
```

Preparação completa experimental (somente medição, preserva políticas e schemas;
limites de partida e pedidos avaliados separadamente; use outro arquivo de saída):

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_latency.py --models qwen2.5:1.5b --cases ideas_full reminders_full arithmetic_full extract_full --identity --ctx 16384 --threads 8 --prime-prefix --startup-target-seconds 180 --repeat 1 --timeout 300 --target-seconds 30 --output reports/speed/full-prefix-prepared-1.5b-repro.json
```

Ensaio contrastivo: quatro pedidos opostos, sem despacho de ferramentas, com
preparação contabilizada separadamente e outro arquivo de saída:

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_latency.py --models qwen2.5:1.5b --cases reminders_full reminders_all_full tasks_pending_full tasks_completed_full --identity --ctx 16384 --threads 8 --prime-prefix --startup-target-seconds 180 --repeat 1 --timeout 300 --target-seconds 30 --output reports/speed/contrastive-filters-prepared-1.5b-repro.json
```

Catálogo descritivo experimental (somente medição, sem integração ao App):

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_progressive_tools.py --model qwen2.5:1.5b --catalog descriptions --ctx 8192 --threads 8 --cases ideas_full reminders_full arithmetic_full extract_full --timeout 180 --target-seconds 30 --output reports/speed/progressive-descriptive-catalog-1.5b-rerun.json
```

Os relatórios ficam fora do Git por política de versionamento. Execute novamente
para regenerá-los em outra instalação. O benchmark de modelo registra falhas em
`quality_pass`/`error`; exit code 0 indica que o relatório foi produzido, **não PASS**.
Não executar várias inferências em paralelo ao comparar resultados.

## O que falta para encerrar a etapa 2

1. Aprovar qualidade e latência de um modelo/contexto para conversa geral com as
   capacidades realmente necessárias, sem omitir políticas ou cortar ferramentas
   silenciosamente. Os candidatos medidos ainda não atendem esse critério.
2. Homologar GUI com startup/warmup do modelo real e entrada/saída de voz. O caminho
   de oito consultas com Tk oculto passou sem LLM; o ensaio separado de voz sintética
   falhou. Nenhum dos dois equivale a esse fluxo completo ou ao hardware de áudio.
3. Validar tarefas frequentes além dessas quatro leituras, com limites definidos
   antes do teste e amostras repetidas.

**Conclusão:** o núcleo de organização pessoal tem uma aceleração concreta e
validada. Não há evidência para dizer que o Jarvis inteiro está rápido ou que o
modelo principal já foi adequadamente substituído.
