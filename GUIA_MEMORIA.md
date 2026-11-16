# Memória e aprendizado do Jarvis — guia prático

## O que significa “aprender” aqui?

O Jarvis **não treina os pesos do modelo** quando você conversa. Ele guarda fatos em
um banco SQLite local e recupera os registros relevantes nas perguntas seguintes.
A busca é lexical: usar um título estável e citar o assunto ajuda a recuperar o fato.
O modelo ainda pode interpretar algo errado; salvar não torna uma afirmação verdadeira.

| Onde está a informação? | Serve como memória ativa? |
| --- | --- |
| **Memórias ativas** | Sim: registros locais usados na recuperação, quando a memória está habilitada. |
| **Pendentes** | Não: propostas aguardando aprovação humana. |
| **Histórico** | Auditoria de propostas aprovadas/rejeitadas e revisões retidas; não garante que o conteúdo ainda esteja ativo. |
| Conversa do modelo | Contexto temporário e limitado da sessão; não substitui uma memória persistida. |
| Arquivos indexados | Fonte de consulta autorizada; indexar um arquivo não o transforma em memória nem autoriza aprendizado automático. |

## 1. Adicionar sem depender do modelo

1. Pare a sessão para liberar as configurações e abra **MEMÓRIA**.
2. Na aba **Memórias ativas**, clique em **Adicionar**.
3. Escolha um tipo. Para começar, use `preferencia`, título **Estilo de resposta**,
   conteúdo **Prefiro respostas curtas em português, com exemplos quando necessário.**
4. Clique em **Salvar** e confirme. O cadastro manual fica ativo imediatamente.
5. Aguarde a confirmação do banco. Use **Buscar** e selecione o item para conferir o
   conteúdo e a origem `manual`.

O cadastro manual não fabrica uma citação nem uma revisão do modelo. Mesmo tipo e
título normalizado podem substituir um registro existente. **Fechar/Cancelar após
iniciar Salvar não desfaz uma gravação em andamento.** Se a gravação confirmar mas a
releitura falhar, a tela informa as duas coisas: atualize antes de repetir o cadastro.

## 2. Ensinar pela conversa

Com a memória habilitada em **SISTEMA**, envie um pedido explícito, por exemplo:

> Prefiro respostas curtas em português. Proponha uma preferência com título
> “Estilo de resposta”, usando minha primeira frase como evidência literal.

Não basta o Jarvis responder “vou lembrar”. É preciso a chamada de aprendizado ser
aceita pelo serviço e retornar um recibo. Há até **duas tentativas por turno**, e a
citação precisa conter **8–500 caracteres copiados da entrada atual**, sem inventar,
parafrasear ou buscar em conversas antigas.

### A rota faz diferença

| Rota | O que acontece com uma nova proposta válida? |
| --- | --- |
| Pipeline local normal | Fica **Pendente**. |
| Pipeline local com **MODO AUTÔNOMO** ativado antes de iniciar | Preferências, projetos, aprendizados e os quatro tipos SQL podem ser autoaprovados; itens sinalizados para revisão, lembretes e rotinas continuam pendentes. |
| Econômico Gemini | O campo estruturado de resposta pode gerar propostas **Pendentes**; não há ferramenta de escrita direta. Aprendizado é desabilitado quando o pedido contém áudio, mesmo com texto junto. |
| Gemini Live | Ferramentas de escrita geram propostas **Pendentes** e exigem a transcrição de **entrada** daquele turno. Sem ela, a proposta é recusada. |

O checkbox autônomo é **somente da rota local**. Não muda a política do Gemini e não
aprova pendências antigas. A janela de revisão normalmente usa o serviço não autônomo
compartilhado; seu cabeçalho descreve **esse serviço**, não todos os runtimes.

No local, uma transcrição Whisper pode ser usada como entrada. Uma transcrição
incorreta também pode originar uma proposta incorreta: confira o conteúdo. Web,
arquivo, resumo do modelo, tela e saída de ferramenta não substituem a sua citação.
Depois de pesquisar web, o aprendizado fica bloqueado naquele turno, mesmo se a busca
falhar. Faça um novo pedido contendo o fato que você deseja guardar.

## 3. Revisar uma proposta

1. Pare a sessão e abra **MEMÓRIA → Pendentes**.
2. Selecione a proposta. Confira tipo, título, conteúdo, **evidência literal**, origem,
   sessão/turno e campos extras de lembrete/rotina.
3. Confira o aviso de substituição se já existir memória com o mesmo tipo/título.
4. Use **Aprovar e ativar…** ou **Rejeitar…** e confirme.
5. Veja o resultado em **Memórias ativas** e **Histórico**.

A aprovação grava memória, revisão e status da proposta atomicamente no SQLite.
Rejeitar não cria memória ativa. O histórico retém até 200 propostas finalizadas e
200 revisões; a fila de pendências tem limite 500. Uma edição manual não cria uma
nova revisão de aprendizado. O histórico não registra um campo específico de
“aprovador”; não interprete toda revisão aprovada como aprovação humana.

## 4. Entender o recibo

| Resultado | O que você pode concluir |
| --- | --- |
| `status=approved` e `memory_active=true` | Esta chamada aprovou o conteúdo e o tornou ativo. |
| `status=pending` | Criou uma proposta para revisão; não é memória ativa. |
| `status=unchanged` | Não fez nova alteração. Verifique `proposal_status` e `memory_active`. |
| `proposal_status=approved` | A proposta foi aprovada anteriormente. Pode ter sido substituída depois. |
| `memory_active=true` | Existe memória ativa equivalente ao conteúdo proposto. Pode ser um cadastro manual, sem proposta associada. |
| `ok=false` / `status=failed` | Não anuncie salvamento. Leia a falha e confira o banco antes de repetir. |

`proposal_id` identifica a proposta; `memory_id` identifica a memória. O campo legado
`id` é um alias de `proposal_id`, não de `memory_id`. Uma memória já cadastrada
manualmente pode retornar `unchanged`, `memory_active=true` e `proposal_id=null`, sem
inventar uma aprovação passada. `pending` e `approved` booleanos descrevem o estado
histórico da proposta; não substituem `status` e `memory_active`.

## 5. Corrigir e conferir em outra sessão

- **Pelo editor:** selecione em Memórias ativas, clique **Editar**, corrija e salve.
- **Pela conversa:** informe o novo fato e peça o **mesmo tipo e título**. No normal,
  revise a nova proposta; no autônomo local, confira o recibo e o Histórico.
- Repetir uma proposta já rejeitada ou substituída **não a reativa**. Para restaurar
  deliberadamente um conteúdo antigo, use o editor manual e confira o resultado.
- Feche e reabra a janela para verificar persistência. Depois, numa nova sessão,
  pergunte pelo assunto com termos do título/conteúdo. A resposta do modelo não é
  uma leitura infalível do banco: confira também a tela.

Exemplo de teste simples:

> Meu projeto Nebulosa usa SQLite. Proponha isso como projeto com título
> “Nebulosa”, citando literalmente a primeira frase.

Após aprovar, inicie outra sessão e pergunte:

> Qual banco de dados usa o projeto Nebulosa, segundo minhas memórias?

Não use senhas, tokens, chaves de API ou dados de acesso como “código de teste”.

## 6. SQL, lembretes e rotinas

Os tipos disponíveis são `preferencia`, `projeto`, `aprendizado`, `lembrete`, `rotina`,
`sql_tabela`, `sql_relacao`, `sql_consulta` e `sql_regra`. Títulos têm até 120
caracteres; conteúdos até 1.000, ou 4.000 nos tipos SQL.

- SQL: cole definições verificadas e confira o conteúdo salvo. **O armazenamento
  atual normaliza whitespace**, inclusive SQL; não o use como cópia fiel de scripts
  com comentários, literais ou formatação significativa. Para código integral, use
  arquivos autorizados/indexados, não memória como substituto do arquivo.
- Lembrete: informe data/hora local explícita quando quiser agendamento. O editor
  aceita `AAAA-MM-DDTHH:MM`; deixar a data vazia não agenda um horário.
- Rotina: exige frase gatilho; horário `HH:MM` e aplicativo observado são opcionais.
  Aprovar a definição não significa executar a ação naquele momento.

Não invente colunas, assinaturas PL/SQL, datas ou gatilhos para preencher campos.

## 7. Esquecer, privacidade e limites

**Memórias ativas → Esquecer…** exige confirmação e remove a memória e as propostas/
revisões relacionadas identificadas pela aplicação. Não é apagamento seguro de disco,
WAL ou backups; não apaga dados já enviados ao Gemini. Os bancos e logs não são
criptografados. Faça backup e gerencie cópias sensíveis separadamente.

Os eventos novos do dispatch autônomo registram metadados, não prompt/evidência ou
argumentos completos. O banco de aprendizado conserva a citação por auditoria; logs
antigos de outras versões podem conter dados completos. **Métricas (logs)** é um
resumo limitado de eventos legíveis, não uma medida de inteligência nem garantia de
que todas as operações foram contabilizadas.

**Consolidar (indisponível)** está desativado: o módulo legado precisa de correção de
schema e atomicidade. Não há consolidação diária ativa, treinamento contínuo de pesos
ou pesquisa ilimitada em background.

## 8. Se a IA ainda não entender

1. Confirme a rota e a opção **Memória personalizada e técnica** antes de iniciar.
2. Separe pergunta sobre funcionamento de um pedido para guardar um fato.
3. Use um fato por pedido, título estável e evidência curta e literal.
4. Confira Pendentes **e** Memórias ativas/Histórico; autoaprovações não ficam na fila.
5. Se houver falha de leitura, preserve o aviso: lista antiga não significa banco vazio.
6. Se o modelo não chamar a ferramenta, use o cadastro manual para não depender dele.
7. Um timeout não prova que nada foi gravado; consulte a tela antes de repetir.

Os testes desta revisão comprovam contratos e operações em bancos temporários e a
interface Tk. Não comprovam, sozinhos, que o modelo real sempre compreende e escolhe
a ferramenta. Veja os resultados e limites em [AUDITORIA_JARVIS.md](<AUDITORIA_JARVIS.md>)
e a configuração geral em [LEIA-ME.md](<LEIA-ME.md>).
