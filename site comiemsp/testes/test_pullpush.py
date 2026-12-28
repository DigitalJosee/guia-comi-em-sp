"""Testes do baixador com a API simulada: python -m unittest discover testes"""

import contextlib
import importlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

pp = importlib.import_module("0_baixa_pullpush")
BASE = 1_700_000_000


def item(i, ts, **extra):
    return {"id": i, "created_utc": ts, "subreddit": "ComiEmSP", "title": i, "author": "alguem", **extra}


class Pullpush(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        for dump, _, _ in pp.TIPOS.values():
            (self.d / dump).write_text(json.dumps(item("velho", BASE)), encoding="utf-8")  # sem \n final
        for p in (mock.patch.object(pp, "DIR", self.d), mock.patch.object(pp.time, "sleep")):
            p.start()
            self.addCleanup(p.stop)
        # paginas de dois itens; "fora" e de outro sub
        self.servidor = [item("velho", BASE), item("a", BASE + 10), item("b", BASE + 20),
                         item("c", BASE + 30), item("fora", BASE + 31, subreddit="Outro")]
        self.falhas = 0

    def get(self, url, timeout, params):
        if self.falhas:
            self.falhas -= 1
            return mock.Mock(status_code=502)
        dados = [x for x in self.servidor if x["created_utc"] > params["after"]][:2]
        return mock.Mock(status_code=200, json=lambda: {"data": dados, "error": None})

    def baixa(self):
        with mock.patch.object(pp.requests, "get", side_effect=self.get), \
                contextlib.redirect_stdout(io.StringIO()):
            pp.baixa("submission")
        return [x["id"] for x in pp.le(self.d / "pullpush_posts.jsonl")]

    def test_baixa_repete_erro_e_retoma_sem_duplicar(self):
        self.falhas = 2
        self.assertEqual(self.baixa(), ["velho", "a", "b", "c"])
        self.servidor.append(item("d", BASE + 40))
        self.assertEqual(self.baixa(), ["velho", "a", "b", "c", "d"])
        self.assertNotIn("author", pp.le(self.d / "pullpush_posts.jsonl")[0])

    def test_junta_sem_repetir_e_guarda_copia(self):
        self.baixa()
        for _ in range(2):
            with contextlib.redirect_stdout(io.StringIO()):
                pp.junta()
        self.assertEqual([x["id"] for x in pp.le(self.d / "r_ComiEmSp_posts.jsonl")], ["velho", "a", "b", "c"])
        self.assertEqual(len(list((self.d / "old_files").iterdir())), 1)

    def test_para_no_primeiro_429(self):
        with mock.patch.object(pp.requests, "get", return_value=mock.Mock(status_code=429)) as g, \
                self.assertRaises(SystemExit):
            pp.pede("comment", 0)
        self.assertEqual(g.call_count, 1)

    def test_desiste_com_mensagem(self):
        self.falhas = 99
        with self.assertRaises(SystemExit):
            self.baixa()



if __name__ == "__main__":
    unittest.main()
