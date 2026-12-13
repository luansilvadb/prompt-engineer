import math
import threading
import uuid


class MCTSNode:
    """Uma versão da skill na árvore de busca. Pode ter vários pais, quando dois caminhos dão no mesmo texto."""

    def __init__(
        self,
        instruction: str,
        parent: "MCTSNode | None" = None,
        feedback: str = "",
        critica: str = "",
        mutation_strategy: str = "",
        depth: int = 0,
        prior: float = 0.5,
    ) -> None:
        self.node_id = str(uuid.uuid4())
        self.instruction = instruction
        self.parent = parent
        self.parents: list[MCTSNode] = [parent] if parent else []
        self.children: list[MCTSNode] = []
        self.feedback = feedback
        self.critica = critica
        self.mutation_strategy = mutation_strategy
        self.depth = depth
        self.prior = prior

        self.visits = 0
        self.q_value = 0.0
        self.sq_q_value = 0.0
        self.virtual_losses = 0  # threads que estão trabalhando abaixo deste nó
        self.raw_reward = 0.0
        self.gate_ab_score = 0.0
        self.gate_post_eval_score = 0.0
        self.is_sufficient = False

        self.tried_strategies: set[str] = set()
        self.reserved_strategies: set[str] = set()
        self.lock = threading.Lock()

    def add_parent(self, parent: "MCTSNode") -> None:
        with self.lock:
            if parent is not self and parent not in self.parents:
                self.parents.append(parent)

    def variance(self) -> float:
        """Variância das recompensas observadas."""
        if self.visits <= 0:
            return 0.0
        mean = self.q_value / self.visits
        return max(0.0, self.sq_q_value / self.visits - mean**2)

    def add_virtual_loss(self) -> None:
        with self.lock:
            self.virtual_losses += 1

    def remove_virtual_loss(self) -> None:
        with self.lock:
            self.virtual_losses = max(0, self.virtual_losses - 1)

    def max_children_allowed(self, progressive_c: float, alpha: float) -> int:
        """Progressive widening: ceil(C * visitas^α). Quanto mais visitado o nó, mais filhos ele pode ter."""
        visits = self.visits + self.virtual_losses
        return max(1, math.ceil(progressive_c * visits**alpha)) if visits > 0 else 1
