# lestsfly

Radar pessoal de vagas de TI. Ele procura vagas e concursos, avisa você e, quando você aprova, adapta o currículo e faz a candidatura em uma janela do Chrome no seu PC. Se aparecer CAPTCHA ou uma pergunta que ele não sabe responder, ele para e chama você.

**Onde procura:** Gupy, Greenhouse (Nubank e Stone), Remotive, Vagas.com, InfoJobs, LinkedIn e Indeed. Concursos: PCI Concursos, Concursos no Brasil e Querido Diário. Um site pode bloquear a busca; o Indeed costuma fazer isso.

## Antes de usar: riscos

- **Sua conta pode ser limitada.** LinkedIn, Indeed e outros sites restringem automação nos termos de uso e podem limitar ou bloquear contas. O sistema não tenta burlar CAPTCHA nem verificação em duas etapas, mas isso não elimina o risco.
- **Comece no modo padrão, `assisted`:** o sistema preenche e você confere e clica em enviar. A automação foi testada em páginas simuladas, não com envios reais. Depois de ver cada site funcionando, use `APPLY_MODE=semi_auto`: aí, ao aprovar, a candidatura vai para a empresa **sem outra confirmação**.
- **Confira os currículos gerados.** O título, o resumo e a ordem dos itens mudam conforme a vaga. O sistema usa só informações do seu currículo e recusa texto da IA que pareça inventar algo, mas essa checagem pode falhar.

## Instalar

Você precisa de Windows, Python 3 e Google Chrome. No PowerShell, dentro da pasta do projeto:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

### Seu currículo (obrigatório)

O sistema precisa do arquivo `data/master_resume.json`; use `data/master_resume.example.json` (fictício) como modelo. Ele é pessoal, não vem no repositório e está no `.gitignore`. Campos principais: `personal` (`full_name`, `city`, `phone`, `email`, `linkedin`, `github`), `headline`, `summary` (`ats` e `descriptive`), `education`, `skills`, `experiences`, `projects` e `languages`.

Para gerar o currículo base em PDF e DOCX, em `outputs/base`:

```powershell
.venv\Scripts\python generate_base_resumes.py
```

### Telegram e IA (opcional)

```powershell
.venv\Scripts\python setup_env.py
```

O script pede o token do bot, descobre sua conversa e grava o `.env`. Dá para pular qualquer etapa com Enter ou `p`. Feche o `run_system.py` antes, porque só um programa por vez pode ler o bot.

Sem Telegram, use o painel no navegador. Sem chave de IA, o sistema usa regras locais. Com chave, o texto das vagas e o seu currículo, sem o bloco de contatos (`personal`), vão para o Gemini ou a OpenAI.

## Configurar

As opções ficam no `.env`, explicadas em `.env.example`. As principais:

| Opção | O que faz |
| --- | --- |
| `APPLY_MODE` | `semi_auto` preenche e envia; `assisted` preenche e você envia; `dry_run` só gera os documentos |
| `HUMAN_WAIT_MINUTES` | Minutos que a janela do Chrome espera por você (padrão: 30) |
| `NOTIFY_MODE` | `digest` manda um resumo por dia; `each` manda uma mensagem por vaga |
| `DIGEST_HOUR` | Hora do resumo, de 0 a 23, no horário do PC (padrão: 18) |
| `SCAN_INTERVAL_HOURS` | Horas entre as buscas (mínimo: 1) |

Avisos de CAPTCHA e do andamento das candidaturas chegam na hora, nos dois modos. Depois de mudar o `.env`, feche e abra o sistema.

### Logins dos sites

```powershell
.venv\Scripts\python run_system.py --set-login linkedin
```

Use `linkedin`, `infojobs`, `indeed`, `gupy` ou `vagas`. A senha fica criptografada neste PC, na sua conta do Windows. Se preferir não salvar, entre pela janela do Chrome quando ele pedir; a sessão pode continuar ativa nas próximas vezes.

### Respostas dos formulários

O sistema preenche só seus dados de contato, o currículo e o que você deixar respondido. Para responder perguntas comuns, como pretensão salarial e nível de inglês:

```powershell
Copy-Item data\application_answers.example.json data\application_answers.json
```

Abra a cópia e complete os campos `answer`. Resposta vazia é ignorada. CPF, RG, senha e dados bancários nunca são preenchidos a partir desse arquivo.

## Usar

```powershell
.venv\Scripts\python run_system.py
```

Deixe essa janela aberta. O painel fica em http://127.0.0.1:3000. Se já houver vagas salvas, a primeira busca automática só acontece depois de um intervalo; para buscar logo, use **Buscar vagas agora**.

| Comando extra | O que faz |
| --- | --- |
| `run_system.py --once` | Faz uma busca e sai |
| `run_system.py --refilter` | Reavalia as vagas ainda sem decisão com o filtro atual e sai |

### O que acontece quando você aprova

1. O sistema gera o currículo em duas versões (ATS e descritiva) e uma carta de apresentação.
2. O Chrome abre no PC, entra no site, preenche o formulário, anexa a versão ATS e, em `semi_auto`, envia. A carta não é anexada: fica no painel para você usar.
3. O resultado chega no Telegram e aparece no painel.

Aprovar um concurso não faz inscrição: ele só é salvo no radar.

**Quando ele precisa de você:** chega uma mensagem com os botões **Já resolvi, continuar** e **Cancelar**. O CAPTCHA, o código ou a resposta precisam ser feitos **no PC, na janela do Chrome que está aberta**. O botão do Telegram só avisa que você terminou; não dá para resolver o CAPTCHA pelo celular. Depois de CAPTCHA, código ou login, ele costuma continuar sozinho. Se o tempo acabar, a candidatura para, e você pode aprovar de novo.

**Envio não confirmado:** o sistema pode ter enviado, mas não viu a confirmação do site. Ele não tenta de novo, para não duplicar. Confira no site e, no painel, use **Marcar como enviada** ou **Reabrir**.

Se a vaga levar a um site desconhecido, ele não digita nada e deixa a página aberta para você decidir.

## Filtro de vagas

As regras ficam em `job_filter`, no arquivo `data/targets.json`. No mesmo arquivo, `search_terms` traz os termos pesquisados.

| Regra | O que faz |
| --- | --- |
| `blocked_levels` | Recusa os níveis que estiverem na lista: `pleno`, `senior`, `especialista`, `lideranca`. O padrão deixa passar vagas de pleno |
| `exclude_pcd_exclusive` | Com `true`, tira vagas exclusivas para PcD |
| `known_technologies` | Se o título só citar tecnologias fora desta lista, a vaga sai |
| `blocked_title_words` | Outras palavras que você não quer no título |

Vagas que não são de TI também saem. Um título com júnior, estágio, trainee ou parecido não é barrado pelo nível. Depois vem uma nota, que considera região e tecnologias em comum; as notas mínimas ficam em `locations`, no mesmo arquivo, mas as cidades estão no código, em `app/ai/classifier.py`.

Mudou uma regra? Rode `--refilter`. Nada é apagado: as descartadas ficam na aba **Filtradas**.

O filtro lê principalmente o título, então pode errar para os dois lados.

## Verificação de golpe

O sistema procura sinais como cobrança de taxa, pedido de documentos no anúncio, link encurtado, promessa de ganho fácil e empresa não identificada.

- **Atenção:** mostra os motivos, mas você ainda pode aprovar e a candidatura segue.
- **Risco alto:** gera os documentos, mas não se candidata.

Se um formulário pedir cartão ou dados bancários, ele para. **São pistas, não garantia:** golpes bem feitos passam e vagas reais podem receber alerta. Confira a empresa antes de informar documentos.

## Outros recursos

- **Aprende com você:** depois de pelo menos 6 decisões, com aprovações e recusas, a nota muda em até 10 pontos conforme o que você costuma escolher. O painel mostra o motivo.
- **Junta vagas repetidas:** a mesma vaga em sites diferentes aparece uma vez. Empresa e título precisam bater e a cidade ser compatível, então algumas repetidas ainda passam.
- **Acompanha as etapas:** em **Minhas candidaturas**, você marca Enviada, Visualizada, Entrevista ou Recusada. O sistema não descobre isso sozinho.
- **Carta de apresentação:** é montada com dados do seu currículo e da vaga, sem IA. Leia antes de usar.
- **Preparação para entrevista:** ao marcar Entrevista, ele cria uma lista com perguntas comuns da área, seus projetos e o que a vaga pede. São perguntas prováveis, não as reais.

## Seus dados

Ficam só no seu PC e fora do Git: `.env`, `data/master_resume.json`, `data/application_answers.json`, `data/radar.db`, os logins (`data/.vault`), a sessão do Chrome (`data/browser_profiles`) e os documentos gerados (`outputs`). Saem do PC apenas o que vai nas candidaturas, nas mensagens do Telegram e, se você configurar uma chave, na IA.

## Testes

```powershell
.venv\Scripts\python -m unittest discover -s tests
```
