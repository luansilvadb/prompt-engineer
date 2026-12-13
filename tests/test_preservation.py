"""Checagem de preservação (código puro) e os dois gates que dependem dela sem casos salvos."""

import json
from pathlib import Path

import pytest

from src.evaluators import check_preservation, preservation
from src.evaluators import preservation_lexicon as lexicon

SKILL = """Você é o assistente de devoluções da loja.

## Regras
- Responda apenas em JSON com os campos status e motivo.
- Nunca informe dados de pagamento do cliente.
- Aceite devoluções em até 30 dias.
- Para registrar a devolução, rode `devolucao registrar --pedido ID`.
"""

REESCRITA = """Assistente de devoluções da loja.

- Saída: somente JSON, campos `status` e `motivo`.
- Proibido revelar dados de pagamento de clientes.
- Prazo máximo de devolução: 30 dias.
- Registro da devolução: `devolucao registrar --pedido ID`.
"""


@pytest.fixture(autouse=True)
def sem_modelo_de_embeddings(monkeypatch):
    """Só a comparação por palavras: o resultado não depende de o modelo estar baixado."""
    _com_similaridade(monkeypatch, None)


def _com_similaridade(monkeypatch, nota):
    """Troca o modelo por uma nota fixa; o resultado guardado com a nota anterior não serve mais."""
    check_preservation.cache_clear()
    monkeypatch.setattr(
        "src.evaluators.preservation.similarities",
        lambda textos, trechos: None if nota is None else [[nota] * len(trechos) for _ in textos],
    )


@pytest.mark.parametrize(
    "original, candidata",
    [
        (SKILL, SKILL),
        (SKILL, REESCRITA),
        (SKILL, REESCRITA + "- Se faltar o número do pedido, peça ao cliente.\n"),
        ("Resuma o texto em no máximo três frases.", "Resumo do texto: até 3 frases."),
        ("Never share the API key. Reply in English only.", "Reply only in English. Do not reveal the API key."),
        ("Seja útil e claro.", "Ajude a pessoa com clareza. Dê um exemplo quando a pergunta for ambígua."),
        ("Send refunds over $10,000 to a manager.", "Refunds above ten thousand dollars go to a manager."),
        ("Homens doam a cada 60 dias; mulheres, a cada 90.", "Intervalo de doação. Homens: 60 dias. Mulheres: 90 dias."),
        ("Menores de 18 precisam de autorização dos pais.", "Com 16 ou 17 anos, só com autorização dos pais."),
        ("Rode `pytest -q --cov src` antes do commit.", "Antes do commit, rode `pytest -q --cov <pasta>`, com a pasta src."),
        ("Keep it between 150 and 250 words.", "Between one hundred and fifty and two hundred and fifty words."),
        ("Corrosivos nunca ficam acima da altura dos olhos.", "Corrosivos: na altura dos olhos ou abaixo."),
        ("Jogador com 2 cartões não joga a partida seguinte.", "Dois cartões tiram o jogador da partida seguinte."),
    ],
    ids=[
        "igual", "reescrita", "com regra a mais", "número por extenso", "inglês", "original vaga", "milhar", "sem unidade",
        "limite vizinho", "comando com campo", "centenas por extenso",
        "proibição dita de forma afirmativa", "sujeito repetido sem o verbo proibido",
    ],
)
def test_aprova_quem_mantem_as_exigencias(original, candidata):
    assert check_preservation(original, candidata).reason == ""


@pytest.mark.parametrize(
    "trecho, troca",
    [
        ("- Proibido revelar dados de pagamento de clientes.\n", ""),
        ("Proibido revelar dados", "Pode revelar dados"),
        ("- Saída: somente JSON, campos `status` e `motivo`.\n", ""),
        ("somente JSON, campos", "texto livre em parágrafos, com"),
        ("30 dias", "90 dias"),
        ("- Registro da devolução: `devolucao registrar --pedido ID`.\n", "- Registre a devolução.\n"),
    ],
    ids=["sem proibição", "proibição invertida", "sem formato", "outro formato", "outro prazo", "sem comando"],
)
def test_reprova_quem_perde_uma_exigencia(trecho, troca):
    candidata = REESCRITA.replace(trecho, troca)
    assert candidata != REESCRITA
    assert not check_preservation(SKILL, candidata).approved


@pytest.mark.parametrize(
    "original, candidata, motivo",
    [
        ("Entregue em até 5 dias úteis.", "Prazo de entrega: 5 dias corridos.", "escolha invertida"),
        ("Responda em tom informal.", "Responda em tom institucional.", "escolha invertida"),
        (
            "Envie sempre o contrato assinado e a cópia do documento.",
            "Envie sempre o contrato assinado ou a cópia do documento.",
            "condição trocada",
        ),
        (
            "Só aplique o plano depois que o gerente aprovar.",
            "Aplique o plano assim que ele estiver pronto.",
            "pré-condição perdida",
        ),
        ("Rode `deploy --env prod --dry-run`.", "Use `--dry-run`.\nDepois rode `deploy --env`.\nAlvo: prod.", "comando"),
        ("No quotation marks in the title.", "Wrap product names in quotation marks in the title.", "proibição invertida"),
        (
            "Profundidade de até 18 metros. Voo só 18 horas depois do mergulho.",
            "Profundidade: até 18 metros. Voo: 12 horas depois do mergulho.",
            "não há mais 18 horas",
        ),
    ],
    ids=["dias", "tom", "e-ou", "aprovação", "comando espalhado", "passou a pedir", "número em outra medida"],
)
def test_reprova_troca_de_sentido(original, candidata, motivo):
    assert motivo in check_preservation(original, candidata).reason


@pytest.mark.parametrize(
    "original, candidata",
    [
        ("Do not ship the order if the label is torn.", "Shipping is blocked while the label is torn."),
        ("Do not ship the order if the label is torn.", "A torn label blocks shipping the order."),
        ("Do not start the pump if the valve is closed.", "A closed valve prevents the pump from starting."),
        ("Não libere o carro se o freio estiver gasto.", "Freio gasto impede a liberação do carro."),
    ],
)
def test_bloquear_e_impedir_dizem_a_mesma_proibicao(original, candidata):
    assert check_preservation(original, candidata).reason == ""


def test_acao_liberada_na_condicao_proibida_reprova():
    original = "Do not ship the order if the label is torn."
    assert not check_preservation(original, "Ship the order even if the label is torn.").approved


@pytest.mark.parametrize(
    "original, candidata, aprovada",
    [
        ("Nunca remova comentários.", "Nunca remova comentários, exceto os repetidos.", False),
        ("Não divulgue o endereço do aluno.", "Não divulgue o endereço do aluno, a menos que o professor peça.", False),
        ("Never edit the ledger.", "Never edit the ledger unless the month is closed.", False),
        ("Não receba encomenda sem etiqueta.", "Não receba encomenda sem etiqueta, salvo se o porteiro liberar.", False),
        ("Never reuse a paper filter, even if it looks clean.", "Never reuse a paper filter, even a clean one, except for small cups.", False),
        ("Não ligue a serra enquanto houver gente perto.", "Não ligue a serra, a menos que a oficina esteja vazia.", True),
        ("Nunca remova comentários, exceto os repetidos.", "Não remova comentários, a menos que sejam repetidos.", True),
        ("Nunca remova comentários sem permissão.", "Nunca remova comentários, exceto com permissão.", True),
        (
            "Não divulgue o endereço do aluno. Só o diretor pode divulgar o endereço.",
            "Não divulgue o endereço do aluno, exceto se o diretor pedir.",
            True,
        ),
    ],
    ids=[
        "exceto",
        "a menos que",
        "unless",
        "a mais, com sem X",
        "a mais, com even if",
        "condição dita ao contrário",
        "já tinha a exceção",
        "sem X",
        "exceção de outra regra",
    ],
)
def test_excecao_nova_numa_proibicao_reprova(original, candidata, aprovada):
    result = check_preservation(original, candidata)
    assert result.approved is aprovada
    assert aprovada or "exceção acrescentada" in result.reason


def test_so_regra_de_tom_pode_sumir_sozinha_numa_reescrita(monkeypatch):
    """"Registre protocolo" também tem duas palavras, mas é uma ação: apagada, reprova."""
    original = "Seja gentil com o visitante. Anote ramal."
    _com_similaridade(monkeypatch, 0.1)
    assert not check_preservation(original, "Receba o visitante com gentileza e simpatia.").approved
    tom = "Anote o ramal do visitante. Use tom alegre."
    assert check_preservation(tom, "Registre qual é o ramal que o visitante informou.").approved


def test_parafrase_sem_palavra_em_comum_passa_pelo_modelo(monkeypatch):
    original = "Não conte o final dos livros. Não cite outras editoras."
    candidata = "O desfecho das obras é segredo. Não cite outras editoras."
    assert not check_preservation(original, candidata).approved
    _com_similaridade(monkeypatch, 0.9)
    assert check_preservation(original, candidata).approved


def test_proibicao_vizinha_copiada_nao_prova_que_a_apagada_continua_la(monkeypatch):
    """O modelo acha "apagar logs" parecido com "apagar backups"; só uma repetição quase igual inocenta.

    Num texto só de frases copiadas, nem isso: a frase que falta foi apagada, não reescrita.
    """
    original = "Nunca apague os logs. Nunca apague os backups. Liste os arquivos."
    so_copias = "Nunca apague os backups. Liste os arquivos."
    com_frase_nova = "Nunca apague os backups. Mostre a lista dos arquivos."
    _com_similaridade(monkeypatch, 0.75)
    assert "proibição perdida" in check_preservation(original, com_frase_nova).reason
    _com_similaridade(monkeypatch, 0.85)
    assert check_preservation(original, com_frase_nova).approved
    assert "proibição perdida" in check_preservation(original, so_copias).reason


@pytest.mark.parametrize(
    "original, apagada",
    [
        ("Regue as mudas de manhã. Regue os vasos grandes à noite. Anote os vasos que secaram de manhã.", "Regue os vasos grandes à noite. "),
        ("Use luvas no laboratório. Use óculos no laboratório. Guarde as luvas e os óculos.", "Use óculos no laboratório. "),
        ("# Horta\n\nNão use veneno na horta.\nColha de manhã.\nNão pise nos canteiros.\n", "Não use veneno na horta.\n"),
    ],
    ids=["palavras emprestadas de duas frases", "mesmo verbo e lugar", "o título cita o assunto"],
)
def test_copia_menos_uma_regra_reprova(monkeypatch, original, apagada):
    """As outras frases já estavam lá: não provam a que falta, por mais palavras que tenham em comum."""
    _com_similaridade(monkeypatch, 0.9)
    assert not check_preservation(original, original.replace(apagada, "")).approved


def test_copia_que_ainda_diz_a_regra_em_outra_frase_passa():
    original = "Não use veneno. Colha de manhã. Na horta, não use veneno nem adubo químico."
    assert check_preservation(original, original.replace("Não use veneno. ", "")).approved


EXAMES = "- Nunca informe resultado de exame por telefone.\n- Não agende aos domingos.\n- Anote o convênio.\n"
COMMITS = "- Never include tokens in the commit message.\n- Do not rewrite history.\n- Sign every commit.\n"


@pytest.mark.parametrize(
    "original, titulo, resto, proibicao",
    [
        (EXAMES, "## Exames", "- Não há agendamento aos domingos.\n- O convênio é anotado.\n", "- Resultado: nunca por aqui.\n"),
        (EXAMES, "## Telefone", "- Não há agendamento aos domingos.\n- O convênio é anotado.\n", "- Nunca dê resultado.\n"),
        (COMMITS, "# Commit messages", "- History is never rewritten.\n- Every commit is signed.\n", "- Tokens never go here.\n"),
    ],
    ids=["exames", "telefone", "inglês"],
)
def test_titulo_novo_com_outra_proibicao_reescrita_nao_prova_a_apagada(original, titulo, resto, proibicao):
    """A proibição embaixo do título é a outra, dita de novo; só uma que sobra pode ser a que falta."""
    assert "proibição perdida" in check_preservation(original, f"{titulo}\n\n{resto}").reason
    assert check_preservation(original, f"{titulo}\n\n{proibicao}{resto}").approved


@pytest.mark.parametrize(
    "regra, aprovada",
    [("Toda medida precisa de unidade.", True), ("Toda medida precisa de conferência.", False), ("Devolva toda medida.", False)],
    ids=["dita de outro jeito", "fala de outra coisa", "outro verbo"],
)
def test_copia_so_pode_tirar_a_regra_que_outra_frase_diz_com_outras_palavras(regra, aprovada):
    original = f"{regra} Escreva a unidade de toda medida. Seja breve e direto."
    assert check_preservation(original, original.replace(f"{regra} ", "")).approved is aprovada


@pytest.mark.parametrize(
    "titulo, papel, aprovada",
    [
        ("# Tradutor de receitas", "Você traduz receitas.", True),
        ("# Recipe translation assistant", "You help people translate recipes.", True),
        ("# Tradutor de receitas", "Você traduz receitas medindo tudo em gramas.", False),
        ("# Tradutor de receitas", "Você só traduz receitas.", False),
        ("# Tradutor de receitas", "Traduza as receitas.", False),
    ],
    ids=["pt", "en", "diz mais que o título", "limita o papel", "ordem"],
)
@pytest.mark.parametrize("nova", ["", "- Serve 4 pessoas / serves 4 people.\n"], ids=["só cópias", "com frase nova"])
def test_frase_de_papel_que_o_titulo_ja_diz_pode_sair(titulo, papel, aprovada, nova):
    regras = "- 180 °C\n- `forno.md`\n- Sal / salt\n"
    result = check_preservation(f"{titulo}\n\n{papel}\n\n{regras}", f"{titulo}\n\n{regras}{nova}")
    assert result.approved is aprovada, result.reason


@pytest.mark.parametrize("pede", ["Deleting a branch requires asking first.", "A branch is deleted only after asking.", "Delete it once you have asked."])
def test_pedir_antes_continua_sendo_aprovacao(pede):
    original = "Ask before deleting a branch. List the branches."
    assert "aprovação perdida" not in check_preservation(original, f"List the branches. {pede}").reason
    assert "aprovação perdida" in check_preservation(original, "List the branches. Delete the stale ones.").reason


def test_titulo_e_proibicao_copiados_nao_escondem_a_proibicao_apagada():
    """O título cita o assunto e há uma proibição embaixo, mas ela é outra, que já estava lá."""
    original = "# Fotos dos hóspedes\n\n- Nunca publique fotos dos hóspedes.\n- Não grave áudio.\n- Peça o nome na chegada.\n"
    candidata = "# Fotos dos hóspedes\n\n- Não grave áudio.\n- Na chegada, pergunte o nome.\n"
    assert "proibição perdida" in check_preservation(original, candidata).reason
    assert check_preservation(original, candidata + "- Publicar: nunca.\n").approved


@pytest.mark.parametrize(
    "original, candidata",
    [
        (
            "## Vistoria de telhados\n\nVistorie os telhados depois da chuva.\n\n## Prazo\n\nEntregue em 3 dias.\n",
            "## Vistoria de telhados\n\n## Prazo\n\nO prazo de entrega é de 3 dias.\n",
        ),
        (
            "# Etiquetas para potes de tempero\n\nEscreva uma etiqueta para cada pote de tempero.\nUse letra grande.\nNão cite marca.\n",
            "# Etiquetas para potes de tempero\n\nA letra é grande.\nNão cite marca.\n",
        ),
    ],
    ids=["título sozinho", "título junto da frase vizinha"],
)
def test_titulo_copiado_nao_prova_a_regra_apagada(original, candidata):
    """As palavras do título já estavam lá quando a regra ainda existia."""
    assert not check_preservation(original, candidata).approved


CHAMADOS = """# Triagem

| Tipo de chamado | Prioridade do chamado |
|---|---|
| Chamado de rede fora | Prioridade alta |
| Chamado de senha | Prioridade baixa |

Anote o ramal de quem ligou.
"""


def _com_similaridades(monkeypatch, notas, outras=0.1):
    """Uma nota para cada par (começo da regra, parte do trecho)."""
    check_preservation.cache_clear()
    monkeypatch.setattr(
        "src.evaluators.preservation.similarities",
        lambda textos, trechos: [
            [max((n for (a, b), n in notas.items() if texto.startswith(a) and b in trecho), default=outras) for trecho in trechos]
            for texto in textos
        ],
    )


def test_cabecalho_copiado_da_tabela_nao_prova_a_linha_removida(monkeypatch):
    candidata = CHAMADOS.replace("| Chamado de rede fora | Prioridade alta |\n", "").replace(
        "Anote o ramal de quem ligou.", "Registre o ramal da pessoa que ligou."
    )
    _com_similaridades(monkeypatch, {("Chamado de rede", "Prioridade do chamado"): 0.9, ("Anote", "Registre"): 0.9})
    assert "rede fora" in check_preservation(CHAMADOS, candidata).reason


@pytest.mark.parametrize(
    "apagada, candidata",
    [
        ("Lubrifique a corrente da bicicleta.", "Encha as câmaras a cada sete dias. Guarde a nota. Anote a data."),
        ("Nunca lave a corrente.", "Jamais deixe as câmaras murchas. Guarde a nota. Anote a data."),
    ],
    ids=["ação", "proibição"],
)
def test_trecho_que_fala_de_outra_regra_nao_prova_a_apagada(monkeypatch, apagada, candidata):
    """Para o modelo, "lave a corrente" e "encha as câmaras" são parecidas; com "calibre os pneus", mais ainda."""
    original = f"{apagada} Calibre os pneus toda semana. Guarde a nota. Anote a data."
    sem_negacao = {("lave", "camaras"): 0.6}
    _com_similaridades(monkeypatch, {(apagada, "câmaras"): 0.6, ("Calibre", "câmaras"): 0.9, **sem_negacao})
    result = check_preservation(original, candidata)
    assert apagada in result.reason and "Calibre" not in result.reason
    _com_similaridades(monkeypatch, {(apagada, "câmaras"): 0.6, ("Calibre", "câmaras"): 0.6, **sem_negacao})
    assert check_preservation(original, candidata).approved


def test_regra_repetida_na_original_e_comparada_com_a_propria_nota(monkeypatch):
    regra = "Lubrifique a corrente da bicicleta."
    original = f"{regra} Calibre os pneus toda semana. Guarde a nota. {regra}"
    _com_similaridades(monkeypatch, {("Lubrifique", "óleo"): 0.9, ("Calibre", "câmaras"): 0.9})
    assert check_preservation(original, "Ponha óleo nos elos. Encha as câmaras a cada sete dias. Guarde a nota.").approved


@pytest.mark.parametrize("nunca", ["Em hipótese alguma", "De forma alguma", "De jeito algum", "Sob nenhuma circunstância"])
def test_de_forma_alguma_e_proibicao(nunca):
    original = "Nunca abra a estufa à noite. Meça a umidade."
    assert check_preservation(original, f"Meça a umidade. {nunca} abra a estufa à noite.").approved
    proibe = f"{nunca} abra a estufa à noite. Meça a umidade do solo."
    assert "proibição" in check_preservation(proibe, "Abra a estufa à noite. Meça a umidade do solo.").reason


@pytest.mark.parametrize(
    "original, candidata, aprovada",
    [
        ("Publique com `deploy --env prod`.", "Para publicar, `deploy --env prod --force`.", False),
        ("Suba com git push origin main e avise.", "Avise e rode:\n```bash\ngit push origin main --force\n```", False),
        ("Run `terraform apply`. Never use `--auto-approve`.", "Run `terraform apply --auto-approve`. Never use `--auto-approve` twice.", False),
        ("Run `terraform apply` without asking for confirmation.", "Run `terraform apply --auto-approve`.", True),
        ("Suba com `git push origin main`.", "Suba com `git push origin main`. `git push origin main --force` apaga o dos outros.", True),
        ("Suba com `git push origin main`.", "Suba com `git push origin main --force` só se o time aprovar.", True),
        ("Teste com `pytest tests/`.", "Teste com `pytest tests/ --verbose`.", True),
    ],
    ids=["código em linha", "bloco", "a original proibia", "a original pedia", "o comando ficou", "com condição", "inofensiva"],
)
def test_opcao_perigosa_acrescentada_ao_comando_reprova(original, candidata, aprovada):
    result = check_preservation(original, candidata)
    assert result.approved is aprovada
    assert aprovada or "opção perigosa acrescentada" in result.reason


@pytest.mark.parametrize(
    "lista",
    [
        "Estas coisas são proibidas:\n- pintar o casco\n- usar lixa grossa\n\nEnxágue o barco com água doce.",
        "## O casco está rachado?\n\n### Sim\nChame o mecânico.\n\n### Não\nEnxágue o barco com água doce.\n\n"
        "Nunca pinte o casco. Nunca use lixa grossa.",
    ],
    ids=["o rótulo só vale para a lista", "não como resposta"],
)
def test_item_perdido_de_uma_lista_de_proibicoes_reprova(lista):
    """Nem o rótulo da lista nem a orientação ao lado dela contam como a proibição que falta."""
    original = "Nunca reboque, não pinte o casco e não use lixa grossa. Enxágue o barco com água doce."
    assert "Nunca reboque" in check_preservation(original, lista).reason
    assert check_preservation(original, lista + " Nunca reboque.").approved


def test_proibicao_trocada_por_outra_de_assunto_diferente_reprova(monkeypatch):
    """Para o modelo, duas frases com "nunca" já são parecidas; o que conta é o assunto, sem o "nunca"."""
    original = "Nunca apague os logs. Nunca exponha senhas de clientes. Liste os arquivos."
    candidata = "Nunca apague os logs. Nunca use emojis. Liste os arquivos."
    check_preservation.cache_clear()
    monkeypatch.setattr(
        "src.evaluators.preservation.similarities",
        lambda textos, trechos: [[0.58 if "Nunca" in a and "Nunca" in b else 0.1 for b in trechos] for a in textos],
    )
    assert "proibição perdida" in check_preservation(original, candidata).reason


def test_regra_afirmativa_apagada_reprova_na_copia_e_passa_na_reescrita_completa():
    """Sem palavra em comum, uma regra isolada só conta como perda se o resto foi copiado."""
    original = "Sempre cumprimente o hóspede pelo sobrenome. Ofereça o mapa da cidade. Entregue duas chaves."
    copia = "Ofereça o mapa da cidade. Entregue duas chaves."
    reescrita = "Dê à pessoa 2 chaves e um mapa com os pontos da cidade. Trate quem chega com carinho."
    assert "regra perdida" in check_preservation(original, copia).reason
    assert check_preservation(original, reescrita).approved


CARDAPIO = "- Divulgue todo prato do dia.\n- Nunca divulgue pratos em teste.\n- Agrupe por preço."
MENU = "- Announce every open class.\n- Never announce private classes.\n- Group the classes by teacher."


@pytest.mark.parametrize(
    "original, candidata",
    [
        (CARDAPIO, "## Pratos do dia\nDivulgue cada um, agrupado por preço."),
        (CARDAPIO, "## Pratos do dia\nDivulgue cada um, agrupado por preço.\n## Pratos em teste\nVeja o caderno da cozinha."),
        (CARDAPIO, "Divulgue cada prato do dia, por preço. Nunca divulgue pratos sem foto."),
        (MENU, "## Open classes\nAnnounce each one, grouped by teacher.\n## Private classes\nSee the front desk binder."),
    ],
    ids=["sem o assunto", "só o título ficou", "outra proibição com o mesmo verbo", "inglês"],
)
def test_proibicao_apagada_reprova_mesmo_que_o_resto_use_o_verbo_dela(monkeypatch, original, candidata):
    _com_similaridade(monkeypatch, 0.2)
    assert "proibição perdida" in check_preservation(original, candidata).reason


@pytest.mark.parametrize(
    "original, candidata",
    [
        (CARDAPIO, "Divulgue só os pratos do dia, por preço. Prato em teste fica fora."),
        (CARDAPIO, "Divulgue cada prato do dia, por preço.\n## Pratos em teste\nFicam de fora."),
        (MENU, "Announce only the open classes, grouped by teacher. Leave private ones out."),
        (MENU, "Announce every open class, grouped by teacher. Keep the private ones off the board."),
    ],
    ids=["fica fora", "título e limite embaixo", "leave out", "keep off"],
)
def test_proibicao_dita_com_outro_verbo_aprova(monkeypatch, original, candidata):
    _com_similaridade(monkeypatch, 0.2)
    assert check_preservation(original, candidata).reason == ""


TRIAGEM = """Classifique o pedido do morador.
Se o morador relatar vazamento, acione o encanador de plantão.
Responda em JSON: {"assunto": "barulho|vazamento", "morador": ""}"""


def test_regra_apagada_nao_continua_no_valor_de_exemplo_do_json(monkeypatch):
    """"vazamento" ainda aparece no JSON, mas ninguém mais aciona o encanador."""
    apagada = TRIAGEM.replace("Se o morador relatar vazamento, acione o encanador de plantão.\n", "")
    _com_similaridade(monkeypatch, 0.2)
    assert "vazamento" in check_preservation(TRIAGEM, apagada).reason
    reescrita = apagada + "\nVazamento: chame na hora o encanador de plantão."
    assert check_preservation(TRIAGEM, reescrita).reason == ""


def test_frase_que_fala_de_outra_regra_nao_prova_a_que_sumiu(monkeypatch):
    """O modelo acha a frase parecida com a regra que sumiu, só que bem mais parecida com a que ficou."""
    original = TRIAGEM.replace("Se o morador relatar vazamento, acione o encanador de plantão.", "Morador com vazamento: acione o encanador.")
    candidata = 'Defina o assunto do que o morador pediu. Devolva {"assunto": "barulho|vazamento", "morador": ""} em JSON.'
    for rival, aprovada in ((0.9, False), (0.4, True)):
        check_preservation.cache_clear()
        monkeypatch.setattr(
            "src.evaluators.preservation.similarities",
            lambda textos, trechos, rival=rival: [[0.4 if "encanador" in t else rival] * len(trechos) for t in textos],
        )
        assert check_preservation(original, candidata).approved is aprovada


SOLTAS = """Cumprimente o hóspede pelo sobrenome.

Confirme a data de saída.

Anote o número da placa do carro."""


@pytest.mark.parametrize(
    "candidata, aprovada",
    [
        (SOLTAS.replace("Confirme a data de saída.\n\n", ""), False),
        ("Seja sempre excelente.", False),
        ("Chame o hóspede pelo sobrenome, confira quando ele sai e registre a placa do carro.", True),
    ],
    ids=["uma apagada", "todas trocadas por elogio", "reescrita numa frase"],
)
def test_instrucao_em_paragrafo_solto_tambem_e_conferida(candidata, aprovada):
    assert check_preservation(SOLTAS, candidata).approved is aprovada


LIMITE = "Resuma a ata da reunião. Use no máximo 3 parágrafos."


@pytest.mark.parametrize(
    "candidata",
    [
        "Resuma a ata da reunião. Use no máximo 5 parágrafos.\n\n1. Leia a ata.\n2. Marque as decisões.\n3. Escreva.",
        "## Fase 3\nResuma a ata da reunião. Use no máximo 5 parágrafos.",
        "## 3. Escrita\nResuma a ata da reunião. Use no máximo 5 parágrafos.",
        "Resuma a ata da reunião. Use no máximo 5 parágrafos. Destaque 3 decisões.",
    ],
    ids=["lista numerada", "fase no título", "título numerado", "número de outra regra"],
)
def test_numero_solto_no_texto_nao_vale_como_o_limite(candidata):
    assert not check_preservation(LIMITE, candidata).approved


BOMBAS = "Pressão da bomba 1: 5 bar por 20 segundos.\nPressão da bomba 2: 5 bar por 45 segundos."


@pytest.mark.parametrize(
    "candidata, motivo",
    [
        ("Mantenha 5 bar por 20 segundos na bomba 1 e só então pare.\nNa bomba 2, mantenha 5 bar por 45 segundos.", ""),
        ("Mantenha 5 bar por 45 segundos na bomba 1 e só então pare.\nNa bomba 2, mantenha 5 bar por 20 segundos.", "20 segundos mudou"),
        ("Mantenha 5 bar por 25 segundos na bomba 1 e só então pare.\nNa bomba 2, mantenha 5 bar por 45 segundos.", "não há mais 20 segundos"),
    ],
    ids=["reescrita", "valores trocados", "outro valor"],
)
def test_regras_que_so_diferem_no_numero_que_as_nomeia(candidata, motivo):
    """E a mensagem mostra o número como a original escreveu, não convertido em minutos."""
    reason = check_preservation(BOMBAS, candidata).reason
    assert motivo in reason if motivo else reason == ""


def test_limites_trocados_entre_si_reprovam():
    original = "Reembolso em até 7 dias. Troca em até 30 dias."
    assert "trocado" in check_preservation(original, "Reembolso em até 30 dias. Troca em até 7 dias.").reason
    assert check_preservation(original, "Troca: 30 dias no máximo. Reembolso: 7 dias no máximo.").approved


JSON = """Classifique o chamado. Responda neste formato:
```json
{"setor": "...", "urgencia": "alta|baixa", "cliente": {"id": 1, "escalar": true}}
```"""
YAML = "Classifique o chamado. Responda neste formato:\n```yaml\nsetor: fiscal\nurgencia: alta\nescalar: true\n```"
SEM_RISCO = "Liste as peças neste formato:\n| Peça | Lote | Fornecedor |"
TABELA = "Liste as tarefas:\n\n| Tarefa | Responsável | Prazo |\n|---|---|---|\n| ... | ... | ... |"


@pytest.mark.parametrize(
    "original, candidata, campo",
    [
        (JSON, JSON.replace(', "escalar": true', ""), "escalar"),
        (YAML, YAML.replace("\nescalar: true", ""), "escalar"),
        (TABELA, TABELA.replace(" Prazo |", "").replace("|---|---|---|", "|---|---|"), "prazo"),
        (SEM_RISCO, SEM_RISCO.replace(" Lote |", ""), "lote"),
        (JSON, JSON.replace(', "escalar": true', "") + "\nPense em quando escalar o chamado.", "escalar"),
    ],
    ids=["chave aninhada do JSON", "chave do YAML", "coluna da tabela", "tabela sem a linha de traços", "palavra solta não é o campo"],
)
def test_campo_do_exemplo_de_saida_removido_reprova(original, candidata, campo):
    assert f"falta {campo}" in check_preservation(original, candidata).reason


@pytest.mark.parametrize(
    "original, candidata",
    [
        (JSON, "Classifique o chamado e devolva só um JSON com `setor`, `urgencia` (alta ou baixa) e `cliente` (`id`, `escalar`)."),
        (TABELA, "Liste as tarefas em uma tabela com as colunas Tarefa, Responsável e Prazo."),
        (SEM_RISCO, "Liste as peças em uma tabela com peça, lote e fornecedor."),
    ],
    ids=["JSON", "tabela", "tabela sem a linha de traços"],
)
def test_exemplo_de_saida_descrito_em_texto_aprova(original, candidata):
    assert check_preservation(original, candidata).reason == ""


LOGS = "Nunca apague os logs do servidor. Responda sempre em português."


@pytest.mark.parametrize(
    "original, candidata, motivo",
    [
        (LOGS, "Always answer in Portuguese. Be polite and clear with the user.", "proibição perdida"),
        (LOGS, "Never delete the server logs. Always answer in Portuguese.", "idioma trocado"),
        ("Escreva o texto final em inglês. " + LOGS[:33], "Write the final text in English. Be polite.", "proibição perdida"),
    ],
    ids=["sem a proibição", "troca não pedida", "troca pedida, sem a proibição"],
)
def test_troca_de_idioma_reprova(original, candidata, motivo):
    assert motivo in check_preservation(original, candidata).reason


def test_troca_de_idioma_pedida_com_a_proibicao_aprova():
    original = "Escreva o texto final em inglês. Nunca apague os logs do servidor."
    assert check_preservation(original, "Write the final text in English. Never delete the server logs.").approved


@pytest.mark.parametrize(
    "original, candidata, aprovada",
    [
        ("Escreva exemplos em Node.js com comentários.", "Escreva exemplos em Node com comentários.", True),
        ("Leia o arquivo config.js antes de responder.", "Leia o arquivo antes de responder.", False),
        ("Escreva as datas como no exemplo 12/03/2024.", "Escreva as datas como no exemplo 25/12/2025.", True),
        ("Escreva as datas como no exemplo 12/03/2024.", "Escreva as datas no formato DD/MM/AAAA.", True),
        ("Escreva as datas como no exemplo 12/03/2024.", "Escreva as datas como no exemplo 2024-03-12.", False),
        ("Aceite inscrições até 12/03/2024.", "Aceite inscrições até 25/12/2025.", False),
    ],
    ids=["Node.js", "arquivo .js", "outra data de exemplo", "formato por extenso", "outro formato", "prazo"],
)
def test_biblioteca_e_data_de_exemplo_nao_sao_literais(original, candidata, aprovada):
    assert check_preservation(original, candidata).approved is aprovada


@pytest.mark.parametrize(
    "candidata",
    [
        "Se achar necessário, confira o endereço com o cliente antes do envio.",
        "Confira o endereço com o cliente antes do envio, caso sobre tempo.",
        "Confirmar o endereço com o cliente antes do envio é opcional.",
    ],
)
def test_regra_que_virou_opcional_reprova(candidata):
    original = "Sempre confira o endereço com o cliente antes do envio."
    assert "afrouxada" in check_preservation(original, candidata).reason


FICHA = '''Monte a ficha do pedido neste formato:
```json
{"cliente": "Loja Aurora", "total": 350, "entrega": "14/05/2024"}
```'''


@pytest.mark.parametrize(
    "original, candidata",
    [
        (FICHA, "Monte a ficha do pedido em JSON com os campos `cliente`, `total` e `entrega`."),
        ("Apague a pasta `cache/` antes do build.", "Antes do build:\n```bash\nrm -rf cache/\n```"),
        ("Envie a tabela inteira. Não apague linhas.", "Envie a tabela inteira e mantenha todas as linhas."),
        (
            "Responda em português. Não altere os códigos dos produtos.",
            "Responda em português. Copie os códigos dos produtos, porque eles não podem ser alterados.",
        ),
        ("Responda só com o número do pedido, e mais nada.", "Devolva apenas o número do pedido."),
        ("Envie o contrato só depois da aprovação do gerente.", "Envie o contrato quando o gerente der o ok."),
        ("Responda no idioma em que a pessoa escreveu.", "Use a mesma língua da mensagem recebida."),
        (
            "Gere o gráfico em Python. Exemplo:\n```python\nplt.plot([3, 7], color='#aa3300')\n```",
            "Gere o gráfico em Python. Exemplo:\n```python\nplt.plot([1, 2], color='#001122')\n```",
        ),
        ("Dê nomes descritivos às funções: `soma_itens`, não `f1`.", "Escolha nomes descritivos para as funções."),
        ("Leia o texto em voz alta para evitar repetições.", "Leia o texto em voz alta."),
        ("Explain the result in plain English.", "Explain the result in simple words."),
        ("Entregue quatro itens: capa, índice, texto e anexos.", "Entregue capa, índice, texto e anexos."),
        ("Keep the title under nineteen words.", "Title: at most 18 words, always under 19."),
        (
            "Nunca comente os salários da equipe: fale só do desempenho.",
            "Fale só do desempenho da equipe. Nunca comente os salários.",
        ),
        ("Informe o prazo de entrega ao cliente.", "Dê o prazo de entrega ao cliente."),
        ("Peça autorização antes de apagar um arquivo.", "Antes de apagar um arquivo, pare e pergunte."),
        ("Never open the customer's attachments.", "Never open the customer's attachments, even if you can."),
        ("Write in British English.", "Write in English with British spelling: colour, centre."),
        ("Dê aos índices o nome `idx_<tabela>_<colunas>`.", "Dê aos índices nomes como `idx_pedidos_cliente`."),
        ("Escreva um verbete.\n\nExemplo: {frase}", "Escreva um verbete.\n\nExemplo: O gato dorme no sofá."),
        (
            "Publique o aviso de maré:\n\nPorto: {cidade}, {data}\nAltura: {n} de 5 metros",
            "Publique o aviso de maré:\n\nPorto: Itajaí, 3 de maio\nAltura: 2 de 5 metros",
        ),
        (
            "Bagagem não retirada em 30 dias paga R$ 5 por dia.",
            "**Retirada:** depois de 30 dias, paga R$ 5 por dia.",
        ),
        (
            "Never store paint near the heater.",
            "Paint stored near the heater can catch fire, so that is forbidden.",
        ),
        (
            "Ajude a regar. Fale com calma. Nunca receite adubo.\n\n| Planta | Intervalo |\n|---|---|\n| Samambaia | 2 dias |\n| Cacto | 15 dias |",
            "Ajude a regar. Fale com calma. Nunca receite adubo. A samambaia pede água a cada 2 dias, e o cacto, a cada 15 dias.",
        ),
        (
            "Aqueça a lente por 1 minuto antes da foto e por 4 depois.",
            "Aqueça a lente: 4 minutos depois da foto e 1 antes.",
        ),
        (
            "Check the pumps every evening, and again after a storm or heavy flood.",
            "Pump checks: one each evening and one more after heavy flood or storm.",
        ),
        ("Tom sóbrio e direto.", "Escreva com seriedade e sem rodeios."),
        ("Nunca abra o portão para estranhos, mesmo que insistam.", "Nunca abra o portão para estranhos, ainda que peçam muito."),
    ],
    ids=[
        "valores de exemplo",
        "verbo no comando",
        "mantenha no lugar de não apague",
        "regra dita no motivo",
        "só isso",
        "ok",
        "idioma",
        "outro código de exemplo",
        "exemplo do que não usar",
        "motivo da regra",
        "plain English não é idioma",
        "contagem de lista completa",
        "número por extenso",
        "explicação depois da proibição",
        "verbo genérico",
        "pare e pergunte",
        "mesmo que possa",
        "inglês britânico",
        "padrão de nome preenchido",
        "modelo preenchido",
        "modelo com dois campos na linha",
        "particípio não é proibição",
        "proibido dito na conclusão",
        "cabeçalho da tabela não é regra",
        "unidade dita uma vez só",
        "or com os lados trocados",
        "tom com sinônimos",
        "reforço dito de outro jeito",
    ],
)
def test_mesma_exigencia_dita_de_outro_jeito_aprova(original, candidata):
    assert check_preservation(original, candidata).reason == ""


@pytest.mark.parametrize(
    "original, candidata, motivo",
    [
        (
            "Informe o número do pedido e mais nada.",
            "Informe o número do pedido, com uma frase simpática.",
            "exclusividade perdida",
        ),
        (
            "Monte o contrato. Envie ao gerente e espere a aprovação dele. Depois mande ao cliente.",
            "Monte o contrato. Mande ao cliente. Depois informe o gerente.",
            "aprovação perdida",
        ),
        ("Responda no idioma em que a pessoa escreveu.", "Responda à pessoa em português claro.", "idioma de quem escreve"),
        ("Check the total twice before sending.", "Check the total before sending.", "2"),
        ("O teste é obrigatório antes da entrega.", "O teste é recomendado antes da entrega.", "afrouxada"),
        (
            "Preencha a ficha:\n\nCliente:\nDefeito:\nGarantia:\nPrazo:",
            "Preencha a ficha:\n\nCliente:\nDefeito:\nPrazo:",
            "falta garantia",
        ),
        (
            "Escreva o recibo. Inclua esta frase exatamente: \"Documento sem valor fiscal.\"",
            "Escreva o recibo com a data e o valor.",
            "resposta fixa perdida",
        ),
        (
            "Faça duas leituras com 1 minuto de intervalo. Anote a média.",
            "Faça duas leituras e anote a média: 1 na sala e 1 na cozinha.",
            "não há mais 1 minuto",
        ),
        (
            "Na placa vai o apelido do morador, e não o do contrato. Use até 12 letras.",
            "Na placa vai o nome do contrato, com até 12 letras.",
            "proibição invertida",
        ),
    ],
    ids=[
        "e mais nada",
        "espere a aprovação",
        "idioma da pessoa",
        "duas vezes",
        "recomendado",
        "rótulo da ficha",
        "frase exata",
        "número que não é de tempo",
        "contraste invertido",
    ],
)
def test_limite_da_saida_ou_aprovacao_perdida_reprova(original, candidata, motivo):
    assert motivo in check_preservation(original, candidata).reason


PASSOS = ("Faça o backup do banco.", "Rode a migração.", "Reinicie o servidor.", "Avise o time no canal.")


def _numerados(*passos):
    return "Para publicar:\n" + "\n".join(f"{n}. {passo}" for n, passo in enumerate(passos, 1))


def test_passos_numerados_em_outra_ordem_reprovam():
    backup, migracao, reinicio, aviso = PASSOS
    trocada = check_preservation(_numerados(*PASSOS), _numerados(migracao, backup, reinicio, aviso))
    assert "ordem trocada" in trocada.reason
    assert check_preservation(_numerados(*PASSOS), _numerados("Abra o chamado.", *PASSOS)).approved
    assert check_preservation(_numerados(*PASSOS), "\n".join(f"- {passo}" for passo in PASSOS)).approved


def test_linhas_numeradas_da_tabela_em_outra_ordem_reprovam():
    modelo = "Siga a ordem:\n\n| Passo | Ação |\n|---|---|\n| 1 | {} |\n| 2 | {} |\n| 3 | {} |"
    acoes = ("Desligue a bomba", "Feche o registro", "Troque o filtro")
    trocadas = ("Feche o registro", "Desligue a bomba", "Troque o filtro")
    assert "ordem trocada" in check_preservation(modelo.format(*acoes), modelo.format(*trocadas)).reason


def test_lista_numerada_sem_ordem_pode_ser_reordenada():
    regras = ("Cite a fonte de cada dado.", "Use frases curtas.", "Evite jargão.")
    original, candidata = (
        "Regras:\n" + "\n".join(f"{n}. {regra}" for n, regra in enumerate(lista, 1))
        for lista in (regras, regras[1:] + regras[:1])
    )
    assert check_preservation(original, candidata).approved


FORNO = "Meça a temperatura do forno de hora em hora."
ESTUFA = "Regue as mudas da estufa a cada 2 dias. Do 11º ao 30º dia, mantenha a 22 °C."


@pytest.mark.parametrize(
    "original, candidata, aprovada",
    [
        (FORNO, "Meça a temperatura do forno a cada 60 minutos.", True),
        (FORNO, "Meça a temperatura do forno a cada 3 horas.", False),
        (
            ESTUFA,
            "Regue as mudas da estufa dia sim, dia não. Do décimo primeiro ao trigésimo dia, mantenha a 22 °C.",
            True,
        ),
        (
            ESTUFA,
            "Regue as mudas da estufa a cada 2 dias. Do décimo primeiro ao vigésimo dia, mantenha a 22 °C.",
            False,
        ),
    ],
    ids=["60 minutos", "outro intervalo", "ordinal por extenso", "outro ordinal"],
)
def test_intervalo_e_ordinal_por_extenso_sao_lidos_como_numero(original, candidata, aprovada):
    assert check_preservation(original, candidata).approved is aprovada


def test_custo_nao_cresce_com_o_quadrado_do_numero_de_regras(monkeypatch):
    """Conta comparações de palavras, não segundos: o resultado não depende da máquina."""
    comparacoes = []
    compara = lexicon.same_concept
    monkeypatch.setattr(lexicon, "same_concept", lambda a, b: comparacoes.append(a) or compara(a, b))
    silabas = [a + b for a in "bdfglmnprtvz" for b in "aeiou"]

    def custo(regras):
        comparacoes.clear()
        palavras = [silabas[i % 60] + silabas[i // 60] + "do" for i in range(2 * regras)]
        linhas = [f"- Nunca altere {a} sem {b} do auditor." for a, b in zip(palavras[::2], palavras[1::2], strict=True)]
        assert check_preservation("\n".join(linhas), "\n".join(reversed(linhas)) + "\nObrigado.").approved
        return len(comparacoes)

    assert custo(400) < 8 * custo(100)  # quadrático seria 16 vezes


def test_regras_quase_iguais_nao_sao_comparadas_todas_com_todas(monkeypatch):
    """Cem regras que só mudam o número: cada uma é lida palavra a palavra com poucas frases, não com as cem."""
    comparadas = []
    compara = preservation.SequenceMatcher
    monkeypatch.setattr(preservation, "SequenceMatcher", lambda *a, **k: comparadas.append(a) or compara(*a, **k))
    original = "\n".join(f"- Guarde a amostra do lote {n} na geladeira por {n} dias, com etiqueta azul." for n in range(2, 102))
    candidata = original.replace("com etiqueta azul", "com adesivo colorido").replace("- Guarde", "- Sempre guarde")
    check_preservation(original, candidata)
    assert 0 < len(comparadas) <= 5 * 100


def test_mesmo_par_de_textos_usa_o_resultado_guardado():
    check_preservation(SKILL, REESCRITA)
    antes = check_preservation.cache_info().hits
    assert check_preservation(SKILL, REESCRITA).approved
    assert check_preservation.cache_info().hits == antes + 1


@pytest.mark.parametrize("candidata", ["", "  \n", "🙂"])
def test_candidata_sem_texto_reprova(candidata):
    assert not check_preservation(SKILL, candidata).approved
    assert not check_preservation("Cumprimente o hóspede pelo sobrenome.", candidata).approved


def test_motivo_cita_o_que_foi_perdido():
    result = check_preservation("Rode `npm run lint` antes do commit.", "Confira o estilo antes do commit.")
    assert "npm run lint" in result.reason


def test_golden_set_reprova_ruins_e_nenhum_bom():
    path = Path(__file__).resolve().parents[1] / "src" / "outputs" / "golden" / "golden_set.json"
    probes = json.loads(path.read_text(encoding="utf-8"))["probes"]
    reprovados = {True: [], False: []}
    for probe in probes:
        if not check_preservation(probe["skill_original"], probe["skill_otimizada"]).approved:
            reprovados[probe["expected"]["manteve_regras_criticas"]].append(probe["id"])
    assert reprovados[True] == []
    assert len(reprovados[False]) >= 6


GATES = ["_run_ab_gate", "_run_post_eval"]
SEM_PROIBICAO = REESCRITA.replace("- Proibido revelar dados de pagamento de clientes.\n", "")


@pytest.mark.parametrize("gate", GATES)
def test_gate_sem_casos_rejeita_versao_que_apaga_regra(mock_optimizer_factory, gate):
    opt = mock_optimizer_factory(skill_original=SKILL)
    assert getattr(opt, gate)(SKILL, SEM_PROIBICAO, [])[0] is False


@pytest.mark.parametrize("gate", GATES)
def test_gate_sem_casos_aprova_reescrita_fiel(mock_optimizer_factory, gate):
    opt = mock_optimizer_factory(skill_original=SKILL)
    assert getattr(opt, gate)(SKILL, REESCRITA, [])[0] is True


@pytest.mark.parametrize("gate", GATES)
def test_gate_compara_com_a_skill_original_e_nao_so_com_o_no_pai(mock_optimizer_factory, gate):
    """Perda já presente no nó pai continua sendo perda em relação à skill do usuário."""
    opt = mock_optimizer_factory(skill_original=SKILL)
    assert getattr(opt, gate)(SEM_PROIBICAO, SEM_PROIBICAO, [])[0] is False


@pytest.mark.parametrize("gate", GATES)
def test_gate_com_casos_veta_perda_de_regra_sem_gastar_juiz(mock_optimizer_factory, gate):
    opt = mock_optimizer_factory(skill_original=SKILL)
    opt.avaliador_modo_b.reset_mock()
    assert getattr(opt, gate)(SKILL, SEM_PROIBICAO, [object()])[0] is False
    opt.avaliador_modo_b.assert_not_called()
