# Correções de lembretes e busca — 13/11/2026

Implementação concluída para os defeitos selecionados na análise do projeto.

- Criação de lembretes passa pelo armazenamento real e retorna ID e horário normalizado.
- A mesma descrição cria ou atualiza seu lembrete. Descrições longas preservam o texto completo e têm identificação distinta mesmo quando compartilham o começo.
- Listagem de todos os lembretes inclui os concluídos sem gerar SQL inválido.
- Remoção por ID valida o identificador e exige que o registro seja um lembrete; outras memórias ficam protegidas.
- A ação criar_lembrete_local suporta recorrência diária, semanal e mensal. Repetições perdidas avançam para a próxima data futura, e mensalidades no fim do mês preservam o dia original após fevereiro.
- A interface confirma a entrega depois de apresentar o aviso. Falhas de exibição mantêm o lembrete pendente para nova tentativa, inclusive após reinício. Uma interrupção entre exibição e confirmação pode resultar em repetição do aviso; não há garantia de entrega exatamente uma vez.
- As duas buscas de arquivos compartilham o mesmo ranking. O limite é aplicado depois da classificação de todos os candidatos do índice autorizado.
- Extensões restringem a busca por conteúdo, incluindo normalização de caixa e ponto inicial. Filtros inválidos são recusados e extensões não suportadas retornam lista vazia.
- Busca considera acentos e termos relevantes depois da quarta palavra. Continua usando o índice já existente, com retenção limitada dos melhores resultados em memória; o custo cresce com o volume de texto indexado.
- Removido o atalho sem consumidores MemoryStore.buscar_arquivos, que referenciava uma dependência inexistente. A busca pertence a KnowledgeBase.

## Validação

**199 testes selecionados passaram**: 56 regressões e contratos diretos, 109 testes relacionados de memória/aprendizado/políticas/SQLite e 34 testes de interface/inicialização. Foram analisadas as oito fontes alteradas e pip check passou. A suíte global não foi reexecutada; os problemas de isolamento e testes antigos identificados na auditoria permanecem fora deste escopo.

Os testes usam dados temporários e efeitos externos simulados. Na rodada de interface, a inicialização das métricas foi simulada para evitar a consulta meteorológica em background. Não houve conversa real, teste físico de áudio ou uso de contas pessoais.

## Aplicação e migração

Reinicie o Jarvis para carregar as alterações. Os avisos exigem o aplicativo aberto.

A recorrência adiciona recurrence e recurrence_day à tabela memories. Ao abrir um banco anterior, o Jarvis faz um snapshot SQLite consistente, na mesma pasta do banco, antes de acrescentar os campos. A migração foi validada com bancos temporários, incluindo falha no backup. Nenhum banco pessoal foi migrado durante esta execução.

As versões anteriores dos oito arquivos estão em [before](archive/cleanup_2026_11_13/history/validation_fixes_reminders_search_2026_11_13/before). Os [resultados](archive/cleanup_2026_11_13/history/validation_fixes_reminders_search_2026_11_13/results.json) registram hashes, escopo e logs; o [diff](archive/cleanup_2026_11_13/history/validation_fixes_reminders_search_2026_11_13/changes.diff) permite revisar as alterações.
