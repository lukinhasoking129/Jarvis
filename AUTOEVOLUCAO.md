# Evolução sob revisão humana — habilidades declarativas de texto

## O que significa neste Jarvis

“Evolução” aqui é **registrar versões de pequenas transformações de texto**, com
schema, exemplos de entrada/saída, hash e aprovação humana. Não é inteligência
universal, treinamento de pesos, instalação automática de dependências nem
reescrita do próprio Jarvis. Um pedido fora desse subconjunto continua fora das
capacidades desta função; testes aprovados não o tornam realizável.

Operações admitidas: `template`, `replace`, `uppercase`, `lowercase`, `strip`,
`prefix` e `suffix`. O primeiro passo é um template com parâmetros primitivos;
os demais transformam o texto produzido. A especificação é JSON, não Python.
Não há `exec`, scripts de shell, importação dinâmica de código gerado ou novas
permissões para arquivos/rede por meio de uma habilidade.

## Fluxo de uso

1. Abra **Preferências → Sistema → Autoevolução · propostas e habilidades…**,
   descreva a transformação no campo de pedido e clique em
   **Preparar pedido**. Isso apenas preenche o editor da conversa compartilhada:
   confira o texto e **envie você mesmo** pelo modo local ou Gemini que escolheu.
   O painel não troca o modo, não envia silenciosamente e não cria cliente LLM,
   worker, pesquisa web ou chamada de rede independente.
2. A rota local pode propor pelo conjunto de ferramentas disponibilizado pelo
   host. Gemini pode responder com JSON para importação manual; isso não implica
   que ferramentas de mutação locais estejam disponíveis no Gemini. Nenhuma
   dessas respostas autoriza ativação automática.
3. Opcionalmente, cole um objeto JSON puro no campo **Proposta JSON** e clique em
   **Validar proposta**. Use também o campo de pedido para registrar o objetivo.
   Remova cercas de Markdown antes de colar. A UI limita o objetivo de importação
   a 4000 caracteres e o JSON a 65536 caracteres; **Preparar pedido** exige de 8 a
   1000 caracteres. O motor aplica seus próprios limites mais restritos: spec de
   até 32 KiB UTF-8, 16 passos, 12 testes, 100 registros totais e 8 habilidades
   ativas. JSON malformado, chaves duplicadas e valores NaN/Infinity são recusados.
4. Em **Revisão**, use **Atualizar** e selecione uma das últimas 50 propostas.
   Os detalhes são somente leitura: objetivo, especificação, testes, SHA-256,
   estado, data e versão anterior. A lista não fica consultando o armazenamento
   em segundo plano; atualize após alterações feitas por outra entrada.
5. **Aprovar e ativar** só fica disponível para uma proposta pendente com todos
   os testes declarados aprovados. Confira os dados e a confirmação. A aprovação
   é enviada ao **host**, que verifica ociosidade e o hash que você viu; não há
   chamada direta da UI à revisão mutável do armazenamento. Se o host recusar,
   aguarde/atualize e leia o recibo, sem presumir sucesso.
6. **Rejeitar** descarta uma proposta pendente após confirmação. Propostas com
   testes reprovados já têm estado `rejected_tests`; não podem ser ativadas.
7. **Reverter ativa** só se aplica à versão ativa selecionada, mediante confirmação
   e a mesma verificação de hash/ociosidade pelo host. Confira o estado final e o
   recibo. O histórico permanece; isso não desfaz efeitos externos já ocorridos.

A ativação/reversão exige selecionar um perfil local, encerrar a sessão atual e
aguardar seu worker terminar. As ferramentas aprovadas entram no inventário da
**próxima sessão local**; não há hot-reload do código. Limites: 8 habilidades ativas,
100 versões totais preservadas (inclusive rejeitadas), 16 passos/12 exemplos por
versão, especificação de até 32 KiB e saída de até 8000 caracteres. Ao atingir o
limite de versões, o motor recusa novas versões sem apagar histórico silenciosamente.
Nenhuma migração de dados pessoais é feita ao construir o serviço.

A janela é única por App, usa o mesmo tema/host com rolagem e rodapé que os outros
painéis e transfere/restaura o grab de Configurações quando necessário. Fechar a
janela não para a conversa nem apaga propostas. O host guarda o histórico em
`evolution.sqlite3` no diretório de dados do App (não no código-fonte); os testes
não usam esse banco pessoal.

## Exemplo pequeno

Pedido: “Criar uma saudação por nome”. Cole somente o objeto abaixo em **Proposta
JSON**, valide, confira os detalhes e decida separadamente sobre a ativação:

```json
{
  "name": "evo_saudacao",
  "description": "Monta uma saudação pelo nome informado",
  "parameters": {
    "type": "object",
    "properties": {
      "nome": {"type": "string"}
    },
    "required": ["nome"]
  },
  "steps": [
    {"op": "template", "text": "Olá {nome}"}
  ],
  "tests": [
    {"input": {"nome": "Ana"}, "expected": "Olá Ana"}
  ]
}
```

`tests_passed` e `test_count` são contagens. Um exemplo que passa só demonstra a
saída para aquela entrada dentro do interpretador declarativo. Não comprova
semântica geral, ausência de erros em todas as entradas, segurança do computador,
acesso a novas APIs ou qualidade de um modelo.

Estados possíveis do armazenamento: `pending`, `rejected_tests`, `active`,
`archived`, `rejected` e `retired`. Leia o recibo da operação para saber o resultado;
a mera preparação de um pedido, geração de JSON ou validação não significa que
uma versão esteja ativa.

## Inspiração conceitual e diferenças de segurança/licença

O Brahma AI Evo foi consultado **como referência conceitual**, não como código
incorporado. Fontes originais consultadas em 7 de novembro de 2026:

- [README do Brahma AI Evo](https://github.com/titechprabhasolutions/Brahma-Ai-Evo/blob/main/README.md):
  descreve síntese de habilidades, registro dinâmico e auto-heal.
- [Skill Forge](https://github.com/titechprabhasolutions/Brahma-Ai-Evo/blob/main/core/skill_forge.py):
  geração de código Python por LLM, reparos e gravação/registro de features.
- [Skill Crucible](https://github.com/titechprabhasolutions/Brahma-Ai-Evo/blob/main/core/skill_crucible.py):
  verificações AST, resolução de pacotes e execução em subprocesso.
- [Auto Heal Engine](https://github.com/titechprabhasolutions/Brahma-Ai-Evo/blob/main/actions/auto_heal_engine.py):
  análise de exceções e aplicação de patches de código.
- [Licença original](https://github.com/titechprabhasolutions/Brahma-Ai-Evo/blob/main/LICENSE):
  **Source-Available Personal Use License v2.0 — Strict Non-Distribution Edition**.
  Permite uso pessoal local privado/não comercial sob suas condições, mas proíbe
  distribuição/redistribuição do software e derivados. Não é uma licença aberta
  permissiva e citar a origem não concede autorização para copiar/distribuir código.

Por isso, esta implementação é original e deliberadamente menor: não copia o
forge/crucible/auto-heal, não importa módulos do Brahma e não instala o projeto.
O desenho aproveita apenas a ideia geral de proposta → verificação → revisão →
versão/histórico, usando dados declarativos e aprovação humana em vez de código
autônomo e patches no próprio programa.

**Um subprocesso não é um sandbox de sistema operacional.** Timeout e validação
AST não isolam arquivos, rede, credenciais ou processos, nem tornam Python
arbitrário seguro. Essa não é a fronteira de segurança adotada aqui. Também foi
rejeitada a orientação de desabilitar verificação TLS presente no sintetizador
de referência: `verify=False` e contextos SSL sem verificação não são soluções de
confiabilidade e não fazem parte desta função. O interpretador declarativo não
usa rede; a conversa normal conserva as políticas do modo escolhido.

## Evidência e limites de validação

Teste focado da interface:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_evolution_ui -v
```

Nesta entrega, **17 testes focados passaram em 5,135 s** usando Tk real, serviços
sintéticos em memória e um armazenamento real em SQLite temporário (ciclo
propor/ativar/reverter): singleton, transferência/restauração de grab, destruição sem timers
pendentes, editor sem envio automático, importação JSON, recusa de entradas,
detalhes somente leitura, hash previamente mostrado, encaminhamento ao host,
cancelamento, restrições por estado/testes e rodapé em 640×480 com escala Tk 2.0.
Os testes bloqueiam conexões de socket e subprocessos; não criam App completo,
modelos, hardware ou serviços pessoais. A escala Tk simulada não certifica DPI
nativo por monitor no Windows.

### Integração serial deste incremento

`tools/validate_self_evolution.py` gerou `VALIDACAO_AUTOEVOLUCAO.json`:
**233 testes em 33,621 s, OK com 1 skip** por falta de privilégio Windows para
criar symlink (`WinError 1314`). Foram incluídos motor, host e UI de evolução,
App/Tk real com diretório temporário, plugins, políticas e Central host/server.
Sintaxe de 149 fontes aprovada, hashes antes/depois idênticos, nenhum erro Tk
fora da thread dona ou exceção de finalização detectado. O ensaio inteiro levou
37,016 s. Os 27 testes próprios do motor também passaram com ResourceWarning
tratado como erro.

Isso **não é uma validação global do Jarvis**, nem teste de geração por um LLM
real, Gemini, áudio físico ou GPU. O transporte do modelo e as fronteiras de
consentimento/áudio foram simulados; o JSON é executado de verdade pelo motor
limitado, usando SQLite temporário. Não foram usados bancos pessoais. Resultados
históricos não validam automaticamente este incremento.

### Descrição das capacidades na conversa

As instruções das rotas local, Gemini econômico e Gemini Live distinguem agora
memória de autoevolução declarativa. O inventário local determina se propor e
consultar estão disponíveis; Gemini pode explicar o módulo e redigir JSON, mas
não recebe ferramentas locais de teste/ativação por causa dessa explicação.
Encerre a sessão antiga e reinicie o aplicativo para carregar essas instruções.
Respostas antigas no histórico não são evidência das capacidades atuais.

`tools/validate_evolution_prompts.py` gera o relatório separado
`VALIDACAO_PROMPTS_AUTOEVOLUCAO.json`: 362 testes em 44,846 s, OK com 1 skip
por `WinError 1314`, sintaxe de 150 fontes e hashes antes/depois estáveis.
Os seis novos testes verificam serializadores econômico/Live, inventário local
com/sem ferramentas, prompt capturado no runtime do App real e instrução recebida
por um transporte LLM simulado mesmo com resposta antiga no histórico.
Isso comprova a entrega das instruções, não a adesão de um modelo real: não houve
inferência Ollama ou chamada Gemini nesta correção.
