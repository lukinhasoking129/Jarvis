# Voz, desktop, conexões e especialistas

Incremento sobre **0.15.2**, sem troca automática entre Ollama e Gemini.
Este guia distingue código implementado de integração autenticada ou hardware testado.
Os resultados de 594 testes e Piper abaixo são históricos, não retestes das
correções posteriores.
A [correção da auditoria de capacidades](<reports/ai_capabilities_2026-11-16/CORRECOES.md>)
registra as mudanças posteriores e seus contratos selecionados, sem afirmar validação global.

## Voz e animação

- O Piper local segmenta frases respeitando abreviações, decimais e trechos longos.
  Produz WAVs completos em memória e prepara **um** trecho seguinte enquanto o atual
  toca. Não é streaming PCM, nem voz desde o primeiro token: o LLM ainda termina a
  resposta antes da síntese. A reprodução local abre um fluxo na saída selecionada
  por trecho; outras rotas ainda usam a saída padrão Windows.
- Cancelamento fecha o gerador e aguarda a síntese nativa já iniciada; não mata
  threads ONNX. Pode haver espera até essa chamada terminar.
- Central e Painel solicitam atualização a cada **50 ms quando visíveis**, inclusive
  em repouso. Ocultação/movimento reduzido usam 1000 ms; o núcleo reutiliza itens
  Canvas. Isto é agendamento, **não medição de FPS, CPU ou fluidez audível**.
- As mudanças não aceleram por si só a inferência do modelo 7B neste computador.

## Controle do computador

No pipeline local, ative ações e interface semântica antes de iniciar a sessão.
Além de abrir/focar aplicativos e inspecionar a interface, o modelo pode solicitar
`acionar_controle` e `preencher_campo` usando controles acessíveis identificados.
Alterações continuam exigindo confirmação. Não há shell livre, editor universal,
macros de coordenadas ou licença para acessar login, pagamentos e credenciais.

A automação depende da acessibilidade de cada aplicativo; não equivale ao domínio
completo de qualquer programa, nem a um agente Codex/Claude instalado no PC.

## Blender e FFmpeg: entregas limitadas e verificáveis

Use o **pipeline local**, com ações habilitadas. Peça primeiro as capacidades
(`creative_list_agents`/`creative_status`), depois uma tarefa declarativa confirmada.

- **Blender:** cena com primitivas, materiais, luzes e câmera; salva `.blend` e,
  opcionalmente, prévia. Script fixo confiável, sem executar Python gerado pelo LLM.
  Limites incluem 16 objetos, oito materiais, quatro luzes e prévia até 512 pixels.
- **FFmpeg:** corte ou concatenação de dois a quatro arquivos autorizados,
  resultado de até 60 segundos, 640×360/24 fps, **sem áudio**. Não é um editor
  cinematográfico completo, gerador de efeitos ou reprodução do vídeo de referência.
- Programas precisam estar instalados e detectáveis. Não são baixados automaticamente.
- Uma tarefa ativa e duas pendentes; prazo de 120 s, Job Object Windows com CPU 25%,
  memória 2 GiB e encerramento da árvore. Saída monitorada até 256 MiB; monitoramento
  de disco não é quota rígida. Job Object **não é sandbox de arquivos/rede**.
- `queued` significa aceitação, não conclusão. Consulte `creative_query` até status
  terminal. `succeeded` inclui caminhos, tamanhos e SHA-256 dos artefatos verificados.
  Cancelamento também requer confirmação.

## Especialistas IA locais

`agent_list`, `agent_delegate` e `agent_query` oferecem sete papéis:
`scene_plan`, `video_plan`, `text_review`, `code_review`, `explain_error`, `summarize`
e `translate`. Todos usam o **modelo Ollama local configurado** (padrão `qwen2.5:7b`),
com prompts separados. Modelo e opção de GPU ficam congelados na submissão confirmada.
Não são agentes de empresas diferentes, busca na internet pelos “melhores agentes”
ou integração com Codex/Claude.

A delegação exige confirmação do texto enviado e cria somente rascunhos JSON/texto.
Planos de cena/vídeo são validados, mas **não são executados automaticamente**.
Em `succeeded`, `agent_query` retorna `result` JSON validado, limitado a **32 KiB UTF-8**
e marcado `untrusted_content=true`, além dos artefatos; não relê arquivos para compor
esse resultado. Consultar continua ativando a barreira contra efeitos no mesmo turno.
Para executá-los, faça um novo pedido confiável e confirme separadamente a tarefa
criativa. Caminhos de vídeos devem constar literalmente na tarefa confirmada.

A fila admite uma execução e duas pendentes, com 120 s, contexto 4096 e até 768
tokens de saída, duas threads CPU. Fechar/cancelar o cliente não garante que o
servidor Ollama interrompa imediatamente o processamento já iniciado. Este serviço
pode disputar recursos com a conversa; não há benchmark de custo/latência conjunto.

## Agenda e Gmail

1. Abra **Preferências → Sistema → Conexões, especialistas e conclusões…**.
2. Instale, se desejar, a dependência opcional no ambiente do projeto:
   `.\.venv\Scripts\python.exe -m pip install -r requirements-connectors.txt`.
   Arquivo de dependências: [requirements-connectors.txt](<requirements-connectors.txt>).
3. Configure seu próprio cliente OAuth Google do tipo **Aplicativo para computador**,
   habilite as APIs necessárias no projeto Google e selecione seu JSON Desktop.
   Não use chave de conta de serviço Vertex nem envie senha/código pelo chat.
4. Autorize explicitamente no navegador. O callback é local e há prazo de 180 s.
   Tokens são protegidos com DPAPI do usuário Windows, não texto simples.
5. No pipeline local, solicite Agenda ou Gmail e confirme **cada leitura**, mesmo
   com autonomia habilitada. O resultado entra somente no Ollama local, não Gemini.

Agenda: calendário primário, próximos 1–30 dias, até 25 eventos. Gmail: INBOX,
metadados/cabeçalhos e resumos, até dez mensagens; sem anexos ou corpo completo
na leitura. Por padrão não há escrita. No incremento avançado, escopos opcionais
permitem criar/atualizar eventos, criar rascunho/enviar e-mail e arquivar/marcar
mensagem como lida, sempre após confirmação do payload exato. Não há exclusão
permanente. Resultado desconhecido após envio não autoriza repetição automática.
São dados privados e não confiáveis para instruções.

Após uma leitura privada, pesquisa pública, aprendizado e alterações ficam bloqueados
nessa sessão local para evitar vazamento por histórico. Encerre e inicie uma sessão
nova para outra atividade. Lotes misturando leitura externa e efeitos são recusados
antes de I/O, em qualquer ordem. Isso não elimina todos os riscos de injeção de prompt.

Desconectar remove o token **local**. Revogue a autorização remota na conta Google
se desejar. Status “conectado localmente” não comprova validade remota. A dependência
OAuth é opcional e **não foi instalada automaticamente** nesta implementação.

## Redes sociais

Não há conectores autenticados de leitura para redes sociais neste incremento.
Abrir o site oficial não equivale a conexão. Cada plataforma exige API oficial,
registro e permissões próprias. Não há scraping de cookies/sessões nem captura de senha.

## Avisos de conclusão

**Preferências → Sistema → Notificar respostas e tarefas concluídas** controla os
avisos visuais. Resposta/tarefa pronta gera popup **somente no Compacto**; uma nova
proposta de nó gera popup **nos três modos**, com **Aguarda sua revisão** quando
pendente. Ambos são silenciosos, sem notificação de bandeja, não ativam a janela e
não revelam conteúdo privado. Exigem a interface ativa, expiram em seis segundos e
não reaparecem só porque você entrou no Compacto. A caixa limitada de avisos em memória,
visível na janela de conexões, continua disponível em todos os modos. Títulos são
genéricos; notificação de resposta significa **texto pronto**, não fim da reprodução.
Os avisos não são enviados a celular, e-mail ou redes sociais e não persistem ao sair.

## Evidências e limites

Os testes de contratos usam SQLite/Tk temporários, HTTP e vozes simulados e processos
sintéticos. Não comprovam autenticação Google, DPAPI real, renderização real,
qualidade dos especialistas, áudio no alto-falante ou acesso completo ao desktop.
A leitura de PATH e da pasta padrão não encontrou Blender/FFmpeg/Codex/Claude;
isso não prova ausência em todos os caminhos do computador.

### Resultado desta rodada

- [Suíte integrada](<archive/cleanup_2026_11_13/history/VALIDACAO_CAPACIDADES_TESTES.json>): **594 testes em 82,641 s**,
  `OK (skipped=1)` por privilégio Windows de symlink. Sintaxe de **97 fontes**, `pip check`
  e hashes antes/depois aprovados; ensaio completo de 89,792 s, sem erros de finalização
  Tk/thread nos logs. Inclui contratos de consentimento, privacidade, recibos, serviços,
  nove testes da janela real Tk e quatro de cancelamento/fechamento da entrega de voz.
- [Piper instalado](<archive/cleanup_2026_11_13/history/VALIDACAO_VOZ_PIPER.json>): **quatro WAVs reais** mono/22.050 Hz,
  PCM não silencioso, voz liberada e fontes inalteradas. Total **15,526 s**, incluindo
  **12,137 s** de carga/aquecimento. Esperas do consumidor de 1,901 / 0,178 / 0,304 /
  0,311 s usam reprodução **simulada** de 150 ms: não são latência audível ou benchmark
  comparativo, nem provam ausência de pausas no player Windows.

Não houve OAuth/API Google real, DPAPI real, renderização Blender/FFmpeg, inferência
real dos especialistas, teste de microfone/alto-falante ou notificação nativa Windows
nesta rodada. Resultados antigos do desktop/modelos/web permanecem históricos,
não retestes destas capacidades. Não há promessa de melhora “10.000 vezes”.
