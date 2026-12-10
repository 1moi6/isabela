# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repository is

This is the **dissertação de mestrado (PROFMAT/UFMT)** de Isabella Dias Ribeiro dos Santos,
orientada pelo Prof. Dr. Moiseis dos Santos Cecconello, **e a implementação do sistema que ela
descreve**: um sistema multiagente para geração assistida de questões de Matemática do Ensino Médio
(LLM gerador + verificador simbólico via SymPy + crítico didático + orquestrador).

Dois artefatos:
- `dissertacao/` — o texto em LaTeX: Introdução, Caps. 1–7, Considerações finais e Apêndices A–F
  escritos; pré-textuais provisórios (capa, resumo, abstract, siglas) até a migração para o abntex2.
- `banco_curado/` — o banco do produto (85 questões, JSON + PDF), gerado por `sistema/montar_banco.py`.
- `sistema/` — o código Python do sistema (produto educacional; ver `sistema/README.md`).

## Trabalhar no código (`sistema/`)

```
cd sistema
pip install -e ".[dev]"     # sympy, pydantic, pytest, fastapi, python-docx + latex2mathml/mathml2omml
python -m pytest            # 315 testes; NÃO exigem chave de API (usam LLM fake)
python -m pytest tests/test_orquestrador.py -k descarte   # um teste específico
python executar.py          # sobe a interface (requer .[app] e um provedor configurado)
```

Pontos estruturais que não são óbvios pelos nomes de arquivo:
- **O Verificador não usa LLM.** `agentes/verificador.py` delega a `verificacao/` (SymPy puro).
  A ponte entre a prosa da questão e o SymPy é o campo `verificaveis` (`ExpressaoVerificavel` em
  `modelos.py`), que o Gerador preenche — o Verificador nunca interpreta enunciado. É uma
  **lista**: uma questão faz mais de uma afirmação verificável quando articula dois temas ou
  quando a habilidade cobra propriedade além do resultado. O Verificador agrega por conjunção
  (a mais fraca manda) e o Orquestrador continua vendo um veredicto só.
- **`tipo: "propriedade"`** (`verificacao/propriedades.py`) verifica predicados sobre a
  expressão que o estudante deve produzir — reproduz os pontos da tabela, tem o grau declarado,
  coincide com a progressão — em vez de comparar um gabarito. É o que torna 501, 502, 507 e 508
  conferíveis. Predicado ausente não é verificado; nenhum predicado devolve `nao_verificavel`.
- **A política de decisão vive só no Orquestrador** (`agentes/orquestrador.py`): rejeição do
  verificador volta ao Gerador sem passar pelo Crítico; `nao_verificavel` segue ao Crítico;
  3 iterações sem aprovação = descarte. Testes de política usam `LLMFake` (test_orquestrador.py).
- **Provedores de LLM são plugáveis** via `llm/criar_provedor`
  (`anthropic`/`openai`/`gemini`/`deepseek`/`ollama`); dependências de provedor são opcionais no
  `pyproject.toml` — não as torne obrigatórias. Gemini e DeepSeek **não têm módulo próprio**:
  falam o protocolo de chat da OpenAI e são o mesmo `ProvedorOpenAI` com outro `base_url`, outra
  variável de chave e outro modelo padrão (`openai_llm.SERVICOS`). Três invariantes desta camada,
  todas com teste em `test_provedores.py`:
  - **Cada família recusa um parâmetro diferente.** Os modelos atuais da Anthropic rejeitam
    `temperature` (`FAMILIAS_COM_TEMPERATURA`, padrão = não enviar); a família de raciocínio da
    OpenAI rejeita `temperature` e troca `max_tokens` por `max_completion_tokens`
    (`FAMILIAS_DE_RACIOCINIO`). Em ambos, o padrão é enviar e a lista é a exceção.
  - **Modo JSON e teto de saída são obrigatórios em todo provedor.** Sem `response_format`/
    `format: "json"` a disciplina de formato depende só da instrução em prosa — o Sonnet aguenta,
    um modelo pequeno não. Sem teto, o JSON de ~2.300 tokens sai truncado; o Ollama trunca em
    **128 tokens** por omissão, e sem `num_predict` o modelo aberto parece incapaz da tarefa
    quando o problema é de configuração.
  - **Truncamento e resposta vazia levantam exceção**, nunca devolvem JSON pela metade: o
    Orquestrador reage a exceção pedindo concisão (`_gerar_com_folga`), a um JSON incompleto não.
  - Chave ausente num serviço compatível **recusa** em vez de seguir: o SDK da OpenAI não conhece
    `GEMINI_API_KEY` e cairia calado na `OPENAI_API_KEY` — cobrando a conta errada.
- **A interface é FastAPI + HTML/CSS/JS sem passo de build** (`api/main.py` + `docs/` na raiz do
  repositório, não dentro de `sistema/`: é a pasta que o GitHub Pages publica, então existe uma
  cópia só, servida pelo processo local e pelo Pages). Um `POST /api/gerar` produz **uma**
  questão; o lote é o cliente repetindo a chamada, para o professor ver cada questão chegar.
  Nada de Node: `instalar.bat` continua sendo só `pip install`. Ao mexer em `docs/app.css` ou
  `docs/app.js`, suba o `?v=` em `docs/index.html` — senão a correção não chega a quem já visitou.
- **Texto vindo do LLM entra na página por `textContent`, nunca por `innerHTML`** (`docs/app.js`).
- **Modo local vs. compartilhado** (`convites.py`, `usuarios.py`): sem `convites.json` **e**
  sem `usuarios.db` não há autenticação (uso individual); criar o primeiro convite ou a
  primeira conta liga a exigência. O modo depende da **existência** do arquivo, não do
  conteúdo — senão revogar o último convite reabriria o acesso a todos. Por isso `Usuarios` só
  cria o `usuarios.db` ao gravar a primeira conta: criá-lo ao importar tiraria do modo local
  toda instalação individual. `tests/conftest.py` aponta `_usuarios` para um arquivo
  temporário em todos os testes — na node9 o arquivo real existe e ligaria o modo compartilhado.
- **Duas portas de acesso, mesma política** (`identificar` em `api/main.py`): sessão de conta
  (`X-Sessao`) tem precedência sobre convite (`X-Convite`). As contas expõem a mesma interface
  de contagem dos convites (`limite`, `restantes`, `cota`, `usos`, `registrar_*`) com o login no
  lugar do código, e `_registro(quem)` escolhe o registro — teto e banca valem igual para as
  duas. Só o administrador cria contas (o endereço é público); a senha inicial é temporária e,
  até ser trocada, a sessão só alcança `/api/conta*` (as demais rotas respondem **428**, que a
  página trata como "troque a senha", não como bloqueio). Não deixe remover nem rebaixar o
  último administrador ativo (`_ultimo_admin_sairia`).
- **Senha e sessão nunca ficam legíveis no `usuarios.db`**: senha em `scrypt` com sal, sessão
  pelo SHA-256 do token. Login inexistente e senha errada respondem igual (com hash fantasma
  para igualar o tempo), senão a resposta diria quais logins existem.
- **A chave de API de convite viaja por requisição** (cabeçalho `X-Chave-API`, guardada no
  `localStorage` de quem usa) e nunca é gravada. **A de conta pode ficar no servidor**, mas só
  cifrada (Fernet, chave-mestra em `QUESTOES_CHAVE_CIFRA` no ambiente, nunca no banco); sem a
  mestra, recusa-se guardar (503) em vez de gravar em claro, e chave que não decifra é tratada
  como ausente. As respostas trazem só os quatro últimos caracteres. Ordem em
  `_autorizar_chave`: cabeçalho, chave guardada da conta, banca do dono, recusa — a guardada
  vem antes da banca para o dono só pagar quando a pessoa não tem chave. Não volte a guardar
  chave em variável de módulo: com duas pessoas, a segunda sobrescrevia a primeira e o uso de
  uma era cobrado da outra, sem erro visível.
- **Em modo compartilhado, requisição sem chave é recusada (402)** — `_autorizar_chave` em
  `api/main.py`. Antes, `criar_provedor(api_key=None)` fazia o SDK cair na variável de ambiente
  e o dono pagava a geração do convidado, em silêncio e sem teto; a interface só avisava, sem
  travar o botão. Bancar é decisão **por convite** (`usa_chave_do_servidor` em `convites.json`,
  falso por omissão) com `cota_por_convite`, contada só para quem **não** traz a própria chave.
  Por convite, e não global, porque quem já usa a própria chave — orientador e aluna — não deve
  esbarrar numa cota feita para convidados de teste. A cota também pode ser do convite
  (`cota_da_chave_do_servidor`, 0 = sem teto; ausente = vale a global): é como o dono banca a si
  mesmo sem teto. `gerenciar_convites.py banca CODIGO --cota N --usos M` liga num convite já
  emitido; `--usos 0` ao trocar a chave do servidor, para o gasto da anterior não contar.
- **Duas contas por convite, e confundi-las é o erro fácil.** `usos_da_chave_do_servidor` mede
  **gasto do dono** e só sobe quando é a chave dele que paga; `limite_de_geracoes`/`geracoes`
  (`convites.py`) medem **quantas questões a pessoa gerou**, com a chave de quem for — é o
  combinado da pesquisa, não uma trava de gasto. Quem traz a própria chave não aparece na
  primeira conta e aparece na segunda. Foi essa confusão que fez "libere mais cinco" quase
  virar "libere quinze": a aluna gerara 10 questões com a chave dela, então o contador da
  chave do dono estava em 0 e a cota nova valeria inteira. Teto novo em quem já gerou vem com
  `--geradas` (`gerenciar_convites.py limite CODIGO 15 --geradas 10`), senão o teto vale do
  zero. A verificação vem **antes** da autorização de chave e a contagem **depois** dela: um
  402 por falta de chave não pode gastar questão do teto.
  `gerenciar_convites.py listar` mostra o uso de cada convite (`questões: 10/15`) — é por onde
  se confere o combinado sem abrir o JSON.
- **Todo acesso ao banco filtra por dono** (`_FILTRO_DONO` em `banco.py`). Método novo que
  consulte `questoes` sem esse filtro vaza o banco de uma pessoa para outra.
- A **pasta sincronizada** (`sincronizacao.py`) espelha as questões num diretório que o Google
  Drive replica — sem OAuth, sem chamada de rede. Falha ali vira aviso, nunca impede de salvar.
- **Prompts são artefatos da pesquisa** (`prompts/*.md`): serão citados no Apêndice A da
  dissertação. Mudanças neles afetam o texto acadêmico — trate como mudança de conteúdo.
- **A habilidade da BNCC é a origem da especificação, não um rótulo dela.** É o primeiro
  parâmetro; os temas são derivados dela (`especificacao.py`), e o campo `relacao_temas` do
  catálogo decide se dá para escolher entre eles: `conjuntiva` (a habilidade *é* a articulação —
  `EM13MAT507` associa PA a função afim; pedir só a PA é recusado), `enumerativa` (combinar é
  opção) ou `unica`. Não reintroduza a escolha do tema antes da habilidade: era o que permitia
  montar pedidos incoerentes.
- **O catálogo carrega `exigencias` por habilidade** — o que a questão precisa exibir para
  realizá-la. Vão ao Gerador como requisito e ao Crítico como âncora do critério
  `alinhamento_bncc`. Sem elas, uma questão correta, clara e sobre o conteúdo certo passa sem
  cumprir a habilidade (a `EM13MAT402` pede converter álgebra em gráfico; "ache as raízes"
  satisfaz o Verificador e não realiza a habilidade). Habilidade nova **precisa** de exigências.
- O catálogo BNCC (`dados/bncc_em_matematica.json`) tem **transcrições literais** da seção 5.2.1.1,
  conferidas contra `bncc_ensino_medio.pdf` — não parafraseie, não invente códigos/descrições. O
  recorte é a unidade "Funções polinomiais de 1º e 2º graus" que a própria BNCC exemplifica
  (501, 401, 507, 502, 402, 503, 302), mais 303/304/508 por analogia; o segundo agrupamento é
  construção nossa e está marcado como tal. `bloom_sugerido` e `exigencias` também são leitura
  nossa, não texto da Base.
- **Duas categorias de verificabilidade, em dois níveis** — não as confunda. A
  `verificabilidade_esperada` está no catálogo, por habilidade, e diz o que ela *admite*; a
  `garantia_obtida` (`garantia_de` em `modelos.py`, coluna `garantia` no banco) diz o que a
  questão *recebeu*. Se a categoria vivesse só na habilidade, "esta habilidade é verificável"
  seria lido como "esta questão foi verificada" — o erro silencioso nos metadados. A distância
  entre as duas é dado do Cap. 6.
- **Compatibilidade com o que já foi gravado** (três pontes, nenhuma removível): a especificação
  aceita `tema` no singular além de `temas`; `Questao` aceita `verificavel` no singular além de
  `verificaveis`; e `banco.py` preenche `temas` e `garantia` na migração a partir das colunas
  antigas. Sem elas o histórico do professor fica ilegível.
- **Tipo novo de verificação** = módulo em `verificacao/` + uma linha no dicionário
  `_ESTRATEGIAS` + testes + descrição no `prompts/gerador.md`. Os módulos existentes têm 50–160
  linhas: o SymPy é a parte barata; calibrar o *prompt* para o LLM emitir a formalização certa
  é o que custa, e falha em silêncio (`nao_verificavel` não reprova a questão).
- **Quando o CAS não conclui, o veredicto é `nao_verificavel` — nunca `rejeitado`.** Não é
  preciosismo: `function_range(2**x)` devolve `EmptySet` (mas acerta `3*2**x`), e tratar isso
  como cálculo válido reprovaria o gabarito correto, mandando o Gerador "corrigir" o que estava
  certo. Idem `is_increasing`, que precisa ser avaliado **no domínio** (`log(x)` sobre R dá
  `False`). Ao escrever um tipo novo, teste as rotinas do SymPy contra casos conhecidos ANTES.
- **Ferramentas de medição** (todas requerem gerações com provedor real; a suíte usa `LLMFake`;
  resultados em `sistema/medicoes/`): `analisar_logs.py` dá a taxa de `nao_verificavel` por
  tipo, `exportar_medicao.py` transforma o log em `.md` legíveis + índice CSV,
  `gerar_acervo.py` gera o acervo estratificado (`--apenas`, `--provedor`, `--modelo`) e
  `comparar_execucoes.py` põe duas execuções lado a lado, e `medir_basico.py` gera os 15 pares
  fácil/básico que `analisar_basico.py` compara.
- **`exportar_avaliacao.py` não é uma variação do `exportar_medicao.py`** — é o material que vai
  **para o professor**, e o que ele omite é o ponto: resolução (denuncia o erro), garantia obtida
  (é o que o P3 do `plano_experimento_painel.md` investiga; impressa na página fica intestável),
  parecer do Crítico (mediria concordância com o Crítico, não julgamento próprio) e
  `erro_representado` dos distratores. O `_chave.csv` que ele gera **não se envia junto**. Um
  vazamento ali não levanta exceção nem aparece na tela: só se descobre depois de gastar o tempo
  dos avaliadores — por isso `test_exportar_avaliacao.py` testa o sigilo campo a campo.
- **Nenhum destino recebe o texto do LLM cru.** O Gerador escreve Markdown com matemática em
  `$...$`, e os quatro destinos leem essa mistura por um dono só: `marcacao.py` diz onde termina
  o parágrafo, o que é tabela, o que é fórmula e o que é moeda; `tex.py` traduz para LaTeX;
  `word.py` para OOXML; `docs/marcacao.js` para nós da página. A expressão que separa moeda de
  fórmula mora em `marcacao.py` e é importada por `tex.py` — não faça uma segunda cópia dela.
  `docs/marcacao.js` é a tradução da mesma leitura para o navegador: ao mexer num, confira o
  outro. Duas ordens de leitura são regra e não gosto: **moeda e fórmula numa varredura só**
  (o `R$` cru desbalanceia os delimitadores, e a moeda aparece **dentro** da fórmula), e
  **negrito antes da matemática** (`**R$ 35,00**` põe os asteriscos em faixas diferentes se a
  fórmula for lida primeiro; `**` dentro de fórmula não existe em nenhuma das 90 questões).
- **Símbolo solto derruba o pdflatex — erro fatal, não advertência.** `SIMBOLOS` (`tex.py`) é a
  tradução conhecida e `_sobreviventes` é a rede: o que não está em nenhuma das duas é
  descartado, porque `.tex` que não compila é perda total e `compilar()` devolve `False` sem
  levantar exceção. Foi o `✓` da resolução que ensinou isso — 16 das 85 questões do acervo, e
  só no caminho "LaTeX **com** gabarito", que é justamente o que os testes não exercitavam.
  **Há pdflatex nesta máquina** — a nota de que a fonte "não compila aqui" valia para o texto
  da dissertação, não para isto; ao mexer em `tex.py`, compile o acervo inteiro, não uma amostra.
- **A página compõe a matemática com o MathJax versionado em `docs/vendor/`** (`tex-svg`, 2 MB,
  SVG para dispensar arquivos de fonte). Vem junto do repositório e não de um CDN porque a
  página precisa abrir no servidor local do professor, que pode não ter internet — e porque não
  há `npm install` que a busque na hora. Duas configurações não são opcionais (`index.html`): os
  delimitadores são `\(...\)` e **nunca** `$`, senão o MathJax tropeça no "R$ 13,00" da prosa; e
  a lista de pacotes é fechada, para não entrar o `html` com o seu `\href` — que seria um
  `javascript:` escrito por um modelo de linguagem.
- **A ordem das alternativas é sorteada no Gerador** (`alternativas.py`), não pedida ao modelo:
  ele punha a correta primeiro em 38 das 43 questões, e um professor do painel notou. A semente
  é o enunciado (mesma questão, mesma ordem). O sorteio **renumera** as letras citadas no
  gabarito e na resolução ("alternativa A", gabarito "A" ou "D) …") — sem isso o gabarito
  aponta para um distrator e nada acusa, porque o Verificador não lê letra. Só se renumera o
  que vem com nome na frente: "Item a)" e "(7-2a)" têm cara de letra e não são.
- **`basico` é um quarto nível de dificuldade, abaixo do fácil**, criado porque quatro dos cinco
  professores do painel julgaram as questões mais difíceis do que o declarado. O plano do
  acervo usa `DIFICULDADES_DO_ACERVO` (os três níveis originais) e **não** percorre o enum:
  percorrer faria o nível novo entrar e mudar as 90 especificações. Medido com provedor real
  (`medir_basico.py` + `analisar_basico.py`, `medicoes/basico-2026-10-13/`): mais curto em 13 de
  14 pares, sem perda de alinhamento — **mas não combina com Bloom `criar`** (2 das 3 falharam).
  O formulário avisa, sem bloquear: a regra e o texto moram em `COMBINACOES_DESACONSELHADAS`
  (`especificacao.py`) e chegam à página por `/api/opcoes`. Só entra ali o que foi medido.
- **`gabarito conferido` quer dizer "consistente com a formalização declarada"**, não "com o
  enunciado". A Q061 do acervo saiu conferida com $a_1$ errado (o Gerador formalizou errado e o
  SymPy confirmou a formalização); o Verificador aprova também a versão corrigida. A correção
  está em `medicoes/acervo-consolidado/correcoes.json`, e o log fica intacto como registro —
  quem montar o banco curado precisa aplicá-la.
- **O plano de `gerar_acervo.py` é determinístico** (semente fixa): duas execuções recebem as
  mesmas 90 especificações, na mesma ordem, com os mesmos contextos. É o que torna justa a
  comparação entre modelos — não quebre isso introduzindo aleatoriedade sem semente.
- **A suíte não alcança os defeitos que importam.** A medição de 2026-08-07 (`medicoes/`)
  achou três, todos dependentes de escolhas do Gerador impossíveis de antecipar: incógnita
  chamada `E` (número de Euler no SymPy) reprovava gabarito certo; domínio restrito pelo
  contexto (`t >= 0`, `n` natural) reprovava as EM13MAT507/508, que são *sobre* domínio
  discreto; e uma formalização malformada derrubava o ciclo inteiro. **Ao acrescentar tipo
  novo, meça com provedor real — não confie na suíte.**

## Documentos que governam o trabalho (leia antes de editar o texto)

- `projeto_dissertacao_isabella.pdf` — **o projeto**: problema, objetivos, arquitetura, metodologia.
  Orienta *o que* o trabalho é.
- `estrutura_dissertacao_isabella.pdf` — **a estrutura**: capítulos, seções e subseções previstos.
  Orienta *onde* cada conteúdo vai. A numeração e os títulos das seções devem bater com este documento.
- `DOC-20260609-WA0019_260609_180825.pdf` — a **versão rascunho original** da dissertação (Caps. 1–3),
  com muitas repetições e defeitos de compilação. A fonte LaTeX em `dissertacao/` foi **reconstruída a
  partir deste PDF** (o `.tex` original havia sido perdido) já com a revisão aplicada.
- `plano_revisao_dissertacao.md` — o **diagnóstico e plano de revisão**. Contém o mapa de repetições e
  o princípio de correção. Consulte-o antes de mexer no conteúdo dos capítulos.
- `bncc_ensino_medio.pdf` — referência da BNCC (seção 5.2.1, Matemática e suas Tecnologias no EM:
  45 habilidades sob 5 competências específicas). `bncc_ensino_medio.md` é o texto já extraído dele
  — use este para buscar e citar; o PDF fica como fonte de conferência.

## Compilar o documento

Não há toolchain LaTeX no ambiente padrão desta sessão — **a fonte não compila aqui**. A compilação
acontece no Overleaf (a aluna importa este repositório via GitHub) ou localmente:

```
cd dissertacao
pdflatex main && bibtex main && pdflatex main && pdflatex main
```

Arquivo mestre: `dissertacao/main.tex`. Motor: **pdfLaTeX** + **BibTeX** (`natbib`/`plainnat`,
autor-data). Ao editar, prefira mudanças que não dependam de compilar para validar (checar `\label`
↔ `\ref`, chaves de `\cite` ↔ entradas do `.bib`).

## Princípio de edição mais importante: "cada conceito tem um dono"

A revisão inteira deste texto girou em torno de **eliminar repetições**. Ao editar, **não
reintroduza conteúdo que já tem uma casa canônica**. Cada conceito é desenvolvido por extenso em um
único lugar; nos demais, é apenas referenciado com `\ref`. Papel de cada capítulo:

- **Cap. 1** (`cap1_contexto.tex`) — contexto pedagógico ("por que importa para o professor"). **Não**
  explica arquitetura transformer, **não** lista estratégias de mitigação, **não** enuncia a hipótese
  arquitetural por inteiro. Casa canônica do *erro silencioso* (`\label{sec:erro-silencioso}`).
- **Cap. 2** (`cap2_tecnica.tex`) — fundamentação técnica. Casa canônica de: transformer, inferência
  probabilística, taxonomia de erros, CoT/PAL/tool-use/self-consistency, agentes/SMA, CAS/SymPy. A
  **hipótese arquitetural é argumentada por inteiro só em 2.5** (`\label{sec:hipotese}`).
- **Cap. 3** (`cap3_didatica.tex`) — fundamentação didática. Os **seis critérios de qualidade aparecem
  formatados só em 3.4** (`\label{sec:criterios}`). O par "TBR na entrada / SOLO na avaliação" é dito
  uma única vez, em 3.2.3 (`\label{sub:sintese-tax}`).

Cada arquivo de capítulo tem um cabeçalho em comentário `% =====` que reafirma seu papel — respeite-o.

## Convenções desta fonte

- **Bibliografia inferida.** As entradas de `referencias.bib` foram deduzidas do texto (autor + ano) e
  os detalhes (páginas, editora, DOI) são rascunho. Cada entrada a validar está marcada com
  `% CONFERIR`. Não invente dados bibliográficos; mantenha a marca até a aluna confirmar.
- **Todos os capítulos já existem e estão no `\include` do `main.tex`**, com `\label` próprios:
  use `\ref` normalmente entre eles. A regra antiga de referenciar em prosa valia enquanto os
  Caps. 4–6 estavam por escrever; se encontrar remissão em prosa a um capítulo existente, troque
  pela referência cruzada.
- Nome do autor grafado **Pólya** (com acento) no texto corrido.
- Estilo de citação em `natbib` por portabilidade; a migração para `abntex2cite` (padrão ABNT/PROFMAT)
  é uma tarefa aberta e não deve alterar o conteúdo dos capítulos.

## Fluxo de trabalho / Git

- Desenvolver numa branch `claude/<assunto>` (nunca commitar direto na `main`), commitar, push e
  abrir PR em rascunho. A aluna mescla na `main` e sincroniza o Overleaf via GitHub. O histórico
  da `main` é linear — mesclar com rebase, sem commit de merge.
- Ao terminar uma rodada de mudanças no texto, verifique antes do commit: nenhum `[?]`/`??`/chave crua
  no corpo, todo `\ref` com `\label` correspondente, e nenhuma repetição de conteúdo entre casas
  canônicas (ver plano de revisão).

## Tarefas abertas

Migração para o template oficial (abntex2/`abntex2cite`), que traz ficha catalográfica e folha de
aprovação; validação da bibliografia (`% CONFERIR`); agradecimentos (`capitulos/agradecimento.tex` fica em
branco por decisão do orientador; é a aluna quem escreve) e TCLE (Apêndice D é modelo; trocar pelo texto assinado, se diferente) ficam com a
aluna. Painel formal (Seção 6.7) e comparação entre modelos seguem como limitação declarada.

**Apêndices gerados:** `apendice_prompts_texto.tex`, `apendice_exemplos_texto.tex` e
`apendice_tabela_respostas.tex` saem de `dissertacao/gerar_apendices.py` (rode da raiz). Mudou prompt,
banco ou resposta de avaliação? Regere — não edite à mão.

**Estilo pedido pelo orientador (out/2026):** pontuação só quando necessária, conectivos entre as
ideias em vez de travessões e parênteses, poucas subseções de terceiro nível, prosa corrida. Os Caps.
4–7, a Introdução e as Considerações já seguem isso; os Caps. 1–3 (texto original da aluna) ainda não.

A expansão do catálogo tem plano próprio em `plano_expansao_verificacao.md`, com a
classificação das 45 habilidades por verificabilidade. Feitas: Fases 0, 1, 3 e 2a/2b — 15 das 45
habilidades. Aberta: o resto da Fase 2 (2c a 2g, ~25 habilidades).

Segue fora do alcance do SymPy, por natureza e não por falta de implementação: `401` e `402`
(conversão de registro é propriedade do enunciado). Elas declaram `conferido_em_parte`.

A comparação entre modelos tem plano próprio em `plano_teste_modelos.md`: cinco braços (Sonnet
como referência, Haiku 4.5, Gemini 2.5 Flash-Lite, DeepSeek V4 Flash e um aberto local), todos no
mesmo commit, com as mesmas 90 especificações. **Preparado, não executado.** O que se mede é a
taxa de `nao_verificavel` por tipo — se um modelo mais fraco converge com mais iterações, é
evidência a favor da hipótese arquitetural, e é resultado do Cap. 6.
