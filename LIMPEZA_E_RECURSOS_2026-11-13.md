# Limpeza e integração — 13/11/2026

Foram arquivados 280 itens: scripts avulsos, lançadores experimentais, logs,
evidências históricas, 15 ambientes virtuais auxiliares, referências e módulos
legados. A raiz ficou com um ambiente ativo, cinco arquivos batch e nenhum
arquivo `test_*` avulso. Os testes mantidos continuam em `tests/`.

O manifesto em [archive/cleanup_2026_11_13/manifest.json](archive/cleanup_2026_11_13/manifest.json)
registra os caminhos. A limpeza é reversível pelo comando:

```powershell
.\.venv\Scripts\python.exe -B tools\archive_experiments.py --restore
```

Arquivos existentes nunca são sobrescritos na restauração. A pasta temporária
`tmpbvi9uwl7` não pôde ser movida: o Windows retornou acesso negado. Não foram
forçadas alterações de proprietário ou permissões. Esse impedimento está no manifesto.

## Recursos conectados

O pipeline local passou de nove para 27 ações disponíveis, além das extensões já
existentes. A seleção usa uma política comum de capacidade, permissões de memória,
ações, interface semântica e privacidade do modelo.

- Tarefas: criar, listar, concluir e remover, com IDs numéricos de armazenamento.
- Lembretes: criar, listar e remover usando o serviço corrigido anteriormente.
- Ideias: registrar, consultar e incluir no resumo da organização pessoal.
- Rotinas: salvar frase, horário e aplicativo no formato real do banco; listar e
  remover. A ferramenta `criar_rotina_local` evita colisão com as propostas de
  aprendizado `criar_rotina`. A inicialização usa o modo de conversa selecionado,
  com envio único quando o pipeline local fica pronto.
- Busca de arquivos: acesso ao índice autorizado, independente do interruptor de
  memória pessoal.
- Git: status, log, diff e commit das alterações staged, com caminho autorizado.
  Autorize a pasta em Conhecimento; informe o caminho se houver várias pastas.
  Um Git localizado em pasta superior não autorizada é recusado. Commit exige
  confirmação e pode executar hooks do repositório.

Leituras de organização pessoal continuam disponíveis com alterações desativadas,
desde que a memória esteja habilitada. Escritas exigem confirmação. As novas
ferramentas privadas não são oferecidas ao perfil remoto do pipeline. Leitura de
arquivos/Git marca o contexto como privado e bloqueia pesquisa pública e novos
efeitos nessa sessão; lotes misturando leitura externa e escrita são recusados
antes de executar. A rota Live também respeita a memória desativada.

O resumo reúne o estado atual do armazenamento; não é uma reconstrução histórica
da atividade. As rotinas e os avisos continuam dependendo do Jarvis aberto e das
permissões/disponibilidade da sessão. Não foi criado um agendador de sistema.

## Redundâncias retiradas

Foram removidas cinco ferramentas que chamavam outro Ollama com modelo fixo:
geração, refinamento, revisão de código, consulta textual de documentação e resumo.
Esses pedidos são atendidos pelo próprio modelo selecionado na conversa; o acesso
a documentos reais continua usando a busca autorizada, e a pesquisa web mantém
sua autorização própria.

A tela de provedores mostra o perfil selecionado, em vez do status de uma ladder
sem ligação com a sessão. A ladder e o consolidador de memória incompatível foram
arquivados. O núcleo mantém a descoberta real de provedores.

## Ambiente e verificação

O `.venv` estava sem executável e sem diversos arquivos de pacotes. Sua estrutura,
dependências declaradas e pip foram restaurados em Python 3.14.10. O instalador
agora preserva o ambiente existente por padrão e usa `ensurepip` quando necessário.
Não houve instalação de modelos, acesso a contas ou execução de ações pessoais.

- 249 testes na suíte selecionada, incluindo integração, políticas, migração,
  decodificação PyAV, inicialização e widgets Tk: aprovados.
- 50 testes adicionais de núcleo, provedores e configurações após arquivar a
  ladder: aprovados. Há sobreposição com os testes de configurações da primeira rodada.
- `pip check`: aprovado.
- O teste da nova integração cobre criar/concluir/remover tarefas, ideias e rotinas,
  resumo, negação de confirmação, exclusão por tipo, autorização Git, bloqueios de
  privacidade e envio único de rotina.

As verificações usam bancos temporários, modelos e efeitos simulados; o teste Git
cria somente um repositório temporário. A inicialização das métricas é simulada
para evitar consultas meteorológicas. Não há validação de compreensão do modelo,
latência real, áudio físico ou OAuth nesta rodada. A suíte global legada não foi
promovida a PASS; o comando `4_TESTAR.bat` identifica seu escopo selecionado.

Os logs, versões anteriores dos arquivos e recibos ficam em
[reports/cleanup_integration_2026_11_13](reports/cleanup_integration_2026_11_13).
Reinicie o Jarvis para carregar as mudanças.
