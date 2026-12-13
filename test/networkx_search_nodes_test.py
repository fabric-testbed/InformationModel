"""
Equality-only node searches are matched with plain dictionary reads instead of networkx_query.

All NetworkX graphs of a process live in one in-memory store and every lookup (add_node, add_link,
find by name...) scans all of its nodes. Evaluating the query with networkx_query made each scan cost
several ms on a production broker, about half of a full BQM query. The results must not change.
"""
import time
import unittest
import uuid

import networkx as nx
import networkx_query as nxq

import fim.graph.networkx_property_graph as nx_graph
from fim.graph.abc_property_graph import ABCPropertyGraph, PropertyGraphQueryException
from fim.graph.networkx_mixin import NetworkXMixin


def store_like_graph() -> nx.Graph:
    g = nx.Graph()
    for i in range(300):
        attrs = {"GraphID": "g1" if i % 3 else "g2", "NodeID": f"n{i % 100}", "Class": ["A", "B"][i % 2],
                 "Name": f"name{i % 7}"}
        if i % 5 == 0:
            del attrs["Name"]          # attribute missing
        if i % 11 == 0:
            attrs["Name"] = None       # attribute present, value None
        g.add_node(i, **attrs)
    g.add_node(1000)                   # node without any attributes
    return g


class EqualityTermsTest(unittest.TestCase):
    def test_equality_queries_are_recognized(self):
        self.assertEqual([("NodeID", "x")], NetworkXMixin._equality_terms({"eq": ["NodeID", "x"]}))
        self.assertEqual([("GraphID", "g"), ("Class", "A")],
                         NetworkXMixin._equality_terms({"and": [{"eq": ["GraphID", "g"]},
                                                                {"==": ["Class", "A"]}]}))

    def test_other_queries_are_not(self):
        for query in ({"or": [{"eq": ["a", 1]}]},
                      {"and": [{"eq": ["a", 1]}, {"has": "b"}]},
                      {"eq": [("a", "b"), 1]},           # path into a nested attribute
                      {"and": []},
                      {"eq": ["a", 1], "has": "b"},
                      {"not": {"eq": ["a", 1]}},
                      "eq"):
            with self.subTest(query=query):
                self.assertIsNone(NetworkXMixin._equality_terms(query))


class SearchNodesTest(unittest.TestCase):
    def test_same_results_as_networkx_query(self):
        g = store_like_graph()
        queries = [
            {"eq": ["GraphID", "g1"]},
            {"eq": ["NodeID", "n7"]},
            {"eq": ["Name", None]},
            {"eq": ["Name", "name3"]},
            {"eq": ["Missing", None]},
            {"and": [{"eq": ["NodeID", "n7"]}, {"eq": ["GraphID", "g1"]}]},
            {"and": [{"eq": ["GraphID", "g2"]}, {"eq": ["Class", "B"]}, {"eq": ["Name", "name1"]}]},
            {"and": [{"eq": ["GraphID", "nope"]}, {"eq": ["Class", "B"]}]},
            # not equality-only: still evaluated by networkx_query
            {"or": [{"eq": ["NodeID", "n7"]}, {"eq": ["NodeID", "n8"]}]},
            {"and": [{"eq": ["GraphID", "g1"]}, {"has": "Name"}]},
        ]
        for query in queries:
            with self.subTest(query=query):
                self.assertEqual(list(nxq.search_nodes(g, query)), NetworkXMixin._search_nodes(g, query))
                self.assertEqual(list(nxq.search_nodes(g, query)), NetworkXMixin._search_nodes_safe(g, query))

    def test_faster_than_networkx_query(self):
        g = nx.Graph()
        for i in range(5000):
            g.add_node(i, GraphID="g1", NodeID=str(uuid.uuid4()), Class="X", Name=f"n{i}")
        query = {"and": [{"eq": ["NodeID", g.nodes[4000]["NodeID"]]}, {"eq": ["GraphID", "g1"]}]}

        def time_it(search):
            begin = time.perf_counter()
            for _ in range(5):
                self.assertEqual([4000], list(search(g, query)))
            return time.perf_counter() - begin
        self.assertLess(time_it(NetworkXMixin._search_nodes), time_it(nxq.search_nodes) / 3)


class PropertyGraphLookupsTest(unittest.TestCase):
    """Lookups through the property graph, with two graphs in the shared store"""
    def setUp(self):
        self.imp = nx_graph.NetworkXGraphImporter()
        self.g1 = nx_graph.NetworkXPropertyGraph(graph_id=str(uuid.uuid4()), importer=self.imp)
        self.g2 = nx_graph.NetworkXPropertyGraph(graph_id=str(uuid.uuid4()), importer=self.imp)
        for g in (self.g1, self.g2):
            g.add_node(node_id="a", label="NetworkNode", props={"Name": "node-a", "Type": "Server"})
            g.add_node(node_id="b", label="NetworkNode", props={"Name": "node-b", "Type": "Switch"})
            g.add_link(node_a="a", rel="connects", node_b="b")

    def tearDown(self):
        self.g1.delete_graph()
        self.g2.delete_graph()

    def test_lookups(self):
        self.assertTrue(self.g1.node_exists(node_id="a", label="NetworkNode"))
        self.assertFalse(self.g1.node_exists(node_id="a", label="Component"))
        self.assertFalse(self.g1.node_exists(node_id="c", label="NetworkNode"))
        self.assertEqual(["a", "b"], sorted(self.g1.get_all_nodes_by_class(label="NetworkNode")))
        self.assertEqual(["b"], self.g1.get_all_nodes_by_class_and_type(label="NetworkNode", ntype="Switch"))
        self.assertFalse(self.g1.check_node_unique(label="NetworkNode", name="node-a"))
        self.assertTrue(self.g1.check_node_unique(label="NetworkNode", name="node-c"))
        _, props = self.g1.get_node_properties(node_id="a")
        self.assertEqual("node-a", props["Name"])
        # Each graph finds its own node with the same NodeID
        self.assertNotEqual(self.g1._find_node(node_id="a"), self.g2._find_node(node_id="a"))

    def test_errors_are_unchanged(self):
        with self.assertRaises(PropertyGraphQueryException) as ctx:
            self.g1.add_node(node_id="a", label="NetworkNode")
        self.assertIn("a node with this ID exists", str(ctx.exception))
        with self.assertRaises(PropertyGraphQueryException) as ctx:
            self.g1.add_link(node_a="a", rel="connects", node_b="missing")
        self.assertIn("Unable to find node", str(ctx.exception))

    def test_neighbors_come_in_the_order_they_were_added(self):
        # Shift the store's internal IDs by different amounts: the order must not depend on them
        for shift in range(0, 40, 3):
            with self.subTest(shift=shift):
                for _ in range(shift):
                    self.imp.storage.add_blank_node_to_graph("filler", Class="X", NodeID=str(uuid.uuid4()))
                g = nx_graph.NetworkXPropertyGraph(graph_id=str(uuid.uuid4()), importer=self.imp)
                g.add_node(node_id="p", label="NetworkNode")
                g.add_node(node_id="ns", label="NetworkService")
                g.add_link(node_a="p", rel="has", node_b="ns")
                names = [f"if{i}" for i in range(6)]
                for name in names:
                    g.add_node(node_id=name, label="ConnectionPoint")
                    g.add_link(node_a="ns", rel="connects", node_b=name)
                self.assertEqual(names, g.get_first_neighbor(node_id="ns", rel="connects",
                                                             node_label="ConnectionPoint"))
                pairs = g.get_first_and_second_neighbor(node_id="p", rel1="has", node1_label="NetworkService",
                                                        rel2="connects", node2_label="ConnectionPoint")
                self.assertEqual(names, [second for _, second in pairs])
                g.delete_graph()
        self.imp.storage.del_graph("filler")

    def test_deleting_one_graph_keeps_the_other(self):
        self.g1.delete_graph()
        self.assertFalse(self.g1.graph_exists())
        self.assertTrue(self.g2.graph_exists())
        self.assertTrue(self.g2.node_exists(node_id="a", label="NetworkNode"))
        self.g1 = nx_graph.NetworkXPropertyGraph(graph_id=str(uuid.uuid4()), importer=self.imp)


if __name__ == "__main__":
    unittest.main()
