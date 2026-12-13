from src.domain.mcts import MCTSNode


def test_same_text_from_two_parents_is_one_node(mock_optimizer_factory):
    """Dois caminhos que chegam ao mesmo texto dão um nó com dois pais, e os dois recebem a recompensa."""
    opt = mock_optimizer_factory()
    parents = [MCTSNode(f"Instrução {i}") for i in range(2)]

    first = opt._create_child_node(parents[0], "Instrução igual", "c1", "compressao_formalizacao")
    # Espaços nas pontas não fazem outro texto.
    second = opt._create_child_node(parents[1], "  Instrução igual\n", "c2", "variacao_tom")

    assert second is first
    assert first.parent is parents[0]
    assert first.parents == parents
    assert [parent.children for parent in parents] == [[first], [first]]
    opt._emitter.emit_log.assert_any_call("    [Transposition Merge] Nó alinhado com nó existente em DAG.")

    opt.backpropagation(first, 1.0)
    assert [parent.q_value for parent in parents] == [opt.config.gamma] * 2


def test_different_texts_are_different_nodes(mock_optimizer_factory):
    opt = mock_optimizer_factory()
    root = MCTSNode("Instrução")
    children = [opt._create_child_node(root, text, "c", "variacao_tom") for text in ("Texto A", "Texto B")]
    assert root.children == children
    assert children[0] is not children[1]
