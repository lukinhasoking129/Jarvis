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

### Modelos: nenhum candidato aprovado para o inventário completo

| Candidato e contexto | Texto simples | Uma ferramenta | 48 ferramentas |
|---|---|---|---|
| Qwen2.5 7B, 4.096 | Timeout 90,036 s | Timeout 90,013 s | Timeout 90,015 s |
| Qwen2.5 1.5B, 4.096, duas passagens | 66,723 / 23,678 s | 24,014 / 22,227 s; chamada válida | Timeout 90,016 s; depois 6,304 s com resposta incorreta e sem chamada |
| Qwen2.5 3B, 8.192 | Timeout 120,031 s | 76,428 s; chamada válida | Timeout 120,007 s |
| Qwen2.5 1.5B, 8.192, 4 threads, compacto + identidade | Não ensaiado | Não ensaiado | Timeout 150,019 s |
| Qwen2.5 1.5B, 4.096, 8 threads, compacto + identidade | 47,755 / 0,763 s; duas respostas OK | Não ensaiado | Não ensaiado |
| Qwen2.5 1.5B, 16.384, 8 threads, compacto + identidade | Não ensaiado | Não ensaiado | Timeout 240,044 s; depois 30,597 s com argumento inventado: REPROVADO |

Fontes: [7B](<reports/speed/baseline.json>),
[1.5B](<reports/speed/small-15b.json>),
[3B](<reports/speed/medium-3b.json>),
[compacto com identidade](<reports/speed/compact-full-1.5b.json>),
[texto com 8 threads](<reports/speed/compact-text-threads8.json>) e
[inventário completo, contexto 16K e 8 threads](<reports/speed/full-threads8-ctx16k.json>).

Esses ensaios medem decisão HTTP sintética, não a execução da ferramenta e a resposta
final. Uma chamada correta com uma ferramenta não comprova domínio de todas as
capacidades. A resposta de 6,304 s foi **reprovada**, não contada como ganho: o modelo
pediu um ID de usuário em vez de consultar tarefas. Não se deve selecionar 1.5B como
substituto global com base nesse tempo.

Limites de comparação: amostras pequenas; estado quente/cache e carga variáveis;
timeout do cliente não encerra necessariamente o worker do Ollama. Os primeiros
ensaios não incluíam a identidade adicional do host, logo tinham menos contexto que
a sessão completa. Os ensaios rotulados `compacto + identidade` incluem ambos.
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

O inventário completo tem cerca de 31–32 mil caracteres de payload; não há aqui
certificação de que todo esse contexto foi retido pelo modelo de 4.096 tokens.
Esses dados rejeitam os candidatos no cenário ensaiado, mas não isolam uma única
causa nem substituem um benchmark estatístico controlado.

Os modelos 1.5B e 3B foram baixados para o Ollama para os testes. O 7B não foi removido.
Nenhum deles foi aplicado ao perfil pessoal por este trabalho.

## Validação de código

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

Os conjuntos têm testes em comum: **não somar como testes distintos**.
Não representam suíte global, conformidade do LLM, GUI com modelo real ou áudio físico.

## Reproduzir

No PowerShell, na raiz do projeto, com a instalação da etapa 1 preparada:

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_personal_reads.py --populated --output reports/speed/personal-reads-populated.json
.\.venv\Scripts\python.exe -B -m unittest tests.test_speed_policy tests.test_speed_pipeline tests.test_speed_host tests.test_speed_prompts tests.test_speed_benchmark tests.test_local_language_latency tests.test_local_llm tests.test_model_profiles tests.test_runtime_identity -q
.\.venv\Scripts\python.exe -B tools/audit_ai_capabilities.py contracts
```

Ensaio do modelo (Ollama local já iniciado e modelo instalado; não despacha ferramentas):

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_latency.py --models qwen2.5:1.5b --cases full --compact --identity --ctx 8192 --timeout 150 --output reports/speed/compact-full-1.5b.json
```

Os relatórios ficam fora do Git por política de versionamento. Execute novamente
para regenerá-los em outra instalação. O benchmark de modelo registra falhas em
`quality_pass`/`error`; exit code 0 indica que o relatório foi produzido, **não PASS**.
Não executar várias inferências em paralelo ao comparar resultados.

## O que falta para encerrar a etapa 2

1. Aprovar qualidade e latência de um modelo/contexto para conversa geral com as
   capacidades realmente necessárias, sem omitir políticas ou cortar ferramentas
   silenciosamente. Os candidatos medidos ainda não atendem esse critério.
2. Medir tempos completos na GUI, incluindo startup/warmup, entrada e saída de voz.
3. Validar tarefas frequentes além dessas quatro leituras, com limites definidos
   antes do teste e amostras repetidas.

**Conclusão:** o núcleo de organização pessoal tem uma aceleração concreta e
validada. Não há evidência para dizer que o Jarvis inteiro está rápido ou que o
modelo principal já foi adequadamente substituído.
