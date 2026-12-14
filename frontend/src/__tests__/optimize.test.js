import { readFileSync } from "node:fs";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../views/ConsoleView.js", () => ({ ConsoleView: class {} })); // digita os logs aos poucos, até depois do teste

const page = readFileSync("index.html", "utf-8");
const $ = (id) => document.getElementById(id);

describe("iniciar a otimização", () => {
    let stream;
    let posted;

    beforeEach(async () => {
        document.body.innerHTML = new DOMParser().parseFromString(page, "text/html").body.innerHTML;
        Element.prototype.scrollIntoView ??= () => {};
        posted = [];
        stream = undefined;
        vi.stubGlobal("localStorage", { getItem: () => null, setItem() {} }); // o do Node toma o lugar do da página
        vi.stubGlobal("fetch", async (url, options) => {
            if (url === "/api/optimize") posted.push(JSON.parse(options.body));
            return { ok: true, status: 200, json: async () => ({ job_id: "job1" }) };
        });
        vi.stubGlobal("EventSource", class {
            constructor() {
                stream = this;
                this.named = {};
            }
            addEventListener(name, handler) {
                this.named[name] = handler;
            }
            close() {}
        });
        vi.resetModules(); // dom.js guarda os elementos da página quando é carregado
        await import("../index.js");
    });

    async function start(improvement, skill = "Entreviste o usuário sobre o plano.") {
        $("original-skill-input").value = skill;
        $("improve-input").value = improvement;
        $("btn-start-opt").click();
        await vi.waitFor(() => expect(stream).toBeDefined());
        return posted.at(-1);
    }

    it("envia o que o usuário quer melhorar", async () => {
        const body = await start("  quero que questione as minhas decisões \n");
        expect(body.regrasAdicionais).toEqual(["quero que questione as minhas decisões"]);
    });

    it("deixa o campo de fora quando está vazio", async () => {
        const body = await start("   ");
        expect(body.regrasAdicionais).toBeNull();
    });

    it("a barra anda com os minutos gastos", async () => {
        await start("");
        const bar = $("progress-bar-fill");
        const round = (text) => stream.onmessage({ data: JSON.stringify({ text }) });

        round("\n--- Rodada 1 (0 de 30 min) ---");
        expect(bar.style.width).toBe("5%");
        round("\n--- Rodada 4 (15 de 30 min) ---");
        expect(bar.style.width).toBe("50%");
        expect($("progress-panel").querySelector("h2").textContent).toContain("Rodada 4");
    });

    it("conta as campeãs atacadas e mostra a melhor nota", async () => {
        await start("");
        const node = (data) => stream.named.node({ data: JSON.stringify(data) });

        node({ id: "original", parent_id: null, score: 0.5, visits: 2, instruction: "a" });
        node({ id: "campea", parent_id: "original", score: 0.25, visits: 1, instruction: "b" });
        expect($("mcts-dag-hits").textContent).toBe("0");
        node({ id: "campea", parent_id: "original", score: 1, visits: 2, instruction: "b" });
        expect($("mcts-dag-hits").textContent).toBe("1");
        expect($("mcts-node-count").textContent).toBe("2");
        expect($("mcts-best-score").textContent).toContain("100");
    });

    it("os detalhes da versão mostram a ideia e o resultado", async () => {
        await start("");
        const node = { id: "campea", parent_id: null, score: 0.25, visits: 1, instruction: "b" };
        stream.named.node({
            data: JSON.stringify({ ...node, critica: "Triagem (medicina)", feedback: "Prova final: venceu só 1 de 3." }),
        });

        $("tree-canvas").querySelector("[id*=campea]").click();

        expect($("modal-node-critica").textContent).toBe("Triagem (medicina)\n\nProva final: venceu só 1 de 3.");
    });

    describe("ao trocar de skill", () => {
        const enter = (inputType) => (skill) => {
            $("original-skill-input").value = skill;
            $("original-skill-input").dispatchEvent(new InputEvent("input", { inputType }));
        };
        const type = enter("insertText");
        const paste = enter("insertFromPaste");

        it("limpa o que o usuário quis melhorar na anterior", async () => {
            await start("mais perguntas");
            paste("Entreviste o usuário sobre o plano.\nSeja breve.");
            expect($("improve-input").value).toBe("mais perguntas");
            paste("---\nname: outra\n---\nRevise o código.");
            expect($("improve-input").value).toBe("");
        });

        it.each([
            ["sem nome", "Entreviste o usuário sobre o plano.", "Entreviste a equipe sobre o plano."],
            ["com nome", "---\nname: grilling\n---\nEntreviste.", "---\nname: grilling-2\n---\nEntreviste."],
        ])("não apaga ao editar a primeira linha ou o nome de uma skill %s", async (_, skill, edited) => {
            await start("mais perguntas", skill);
            type(edited);
            expect($("improve-input").value).toBe("mais perguntas");
        });

        it("não apaga o que ele acabou de digitar", async () => {
            $("improve-input").value = "antes da primeira skill";
            paste("Entreviste o usuário sobre o plano.");
            expect($("improve-input").value).toBe("antes da primeira skill");
            await start("mais perguntas");
            $("improve-input").value = "para a próxima";
            paste("Revise o código.");
            expect($("improve-input").value).toBe("para a próxima");
        });
    });
});
