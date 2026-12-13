#!/usr/bin/env python3
# MIT License
#
# Copyright (c) 2020 FABRIC Testbed
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.

# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
#
#
# Author: Ilya Baldin (ibaldin@renci.org)

from typing import List, Set, Any
from abc import ABCMeta

import json
import time
import networkx as nx
import networkx_query as nxq

from .abc_property_graph import PropertyGraphQueryException, PropertyGraphImportException, ABCPropertyGraph


class NetworkXMixin(metaclass=ABCMeta):
    """
    A mixin class offering useful functionality to NetworkX-based implementations
    """

    NETWORKX_LABEL = 'Class'
    MAX_RETRIES = 3
    RETRY_DELAY = 0.1

    @staticmethod
    def _equality_terms(query: dict) -> List[tuple] or None:
        """
        If the query only tests attributes for equality - an 'eq' on a plain attribute name, or an 'and'
        of such - return its (attribute, value) pairs, otherwise None
        :param query: networkx_query search query
        :return: list of (attribute, value) or None
        """
        if not isinstance(query, dict) or len(query) != 1:
            return None
        ((op, args),) = query.items()
        if op in ('eq', '=='):
            if isinstance(args, (list, tuple)) and len(args) == 2 and isinstance(args[0], str):
                return [(args[0], args[1])]
            return None
        if op in ('and', '&&') and isinstance(args, (list, tuple)) and len(args) > 0:
            terms = []
            for sub_query in args:
                sub_terms = NetworkXMixin._equality_terms(sub_query)
                if sub_terms is None:
                    return None
                terms.extend(sub_terms)
            return terms
        return None

    @staticmethod
    def _search_nodes(graph: nx.Graph, query: dict) -> list:
        """
        Search nodes like nxq.search_nodes, with the same results. Each lookup scans every node of the
        in-memory store, which holds all graphs of the process; equality-only queries (most FIM
        lookups) are matched with plain dictionary reads, several times faster than evaluating the query.
        :param graph: NetworkX graph to search
        :param query: networkx_query search query
        :return: list of matching node IDs
        """
        terms = NetworkXMixin._equality_terms(query)
        if terms is None:
            return list(nxq.search_nodes(graph, query))
        # Same test as networkx_query's 'eq': the attribute is present and equal to the value.
        # Plain loops: a generator per node would cost more than the comparisons.
        (first_key, first_value), rest = terms[0], terms[1:]
        ret = []
        for n, attrs in graph.nodes.items():
            if first_key in attrs and attrs[first_key] == first_value:
                for key, value in rest:
                    if key not in attrs or not attrs[key] == value:
                        break
                else:
                    ret.append(n)
        return ret

    @staticmethod
    def _search_nodes_safe(graph: nx.Graph, query: dict, max_retries: int = 3, retry_delay: float = 0.1) -> list:
        """
        Search nodes, retrying on RuntimeError caused by
        concurrent graph modification (dictionary keys changed during iteration).
        :param graph: NetworkX graph to search
        :param query: networkx_query search query
        :param max_retries: number of attempts
        :param retry_delay: delay between retries in seconds
        :return: list of matching node IDs
        """
        for attempt in range(max_retries):
            try:
                return NetworkXMixin._search_nodes(graph, query)
            except RuntimeError:
                if attempt < max_retries - 1:
                    time.sleep(retry_delay)
                else:
                    raise

    def _find_node(self, *, node_id: str, graph_id: str = None) -> int:
        """
        Find a node matching this node ID or raise a Query Exception,
        returning an internal integer ID
        :param node_id:
        :return:
        """
        assert node_id is not None
        # this is a bit hacky - works for other graphs, not just us
        if graph_id is None:
            use_graph_id = self.graph_id
        else:
            use_graph_id = graph_id

        query_match = self._search_nodes_safe(self.storage.get_graph(use_graph_id),
                                                {'and': [
                                                    {'eq': [ABCPropertyGraph.NODE_ID, node_id]},
                                                    {'eq': [ABCPropertyGraph.GRAPH_ID, use_graph_id]}
                                                    ]}
                                                )
        if len(query_match) == 0:
            raise PropertyGraphQueryException(graph_id=use_graph_id,
                                              node_id=node_id, msg="Unable to find node")
        if len(query_match) > 1:
            raise PropertyGraphQueryException(graph_id=use_graph_id,
                                              node_id=node_id, msg="Multiple matches found")
        return query_match[0]

    def _find_all_nodes(self) -> List[int]:
        """
        Find all nodes in this graph returning the list of their internal int IDs
        :return:
        """
        query_match = self._search_nodes_safe(self.storage.get_graph(self.graph_id),
                                                {'eq': [ABCPropertyGraph.GRAPH_ID, self.graph_id]})
        if len(query_match) == 0:
            raise PropertyGraphQueryException(graph_id=self.graph_id, node_id=None,
                                              msg="Unable to find graph nodes")
        return query_match

    @staticmethod
    def _get_node_ids_for_list(graph: nx.Graph, nodelist: List) -> List[str] or None:
        """
        Take a list of internal int IDs and return a list of node ids for it for this graph
        :param graph:
        :param nodelist:
        :return:
        """
        assert nodelist is not None
        ret = list()
        for n in nodelist:
            # get node_ids of the path nodes
            ret.append(graph.nodes[n][ABCPropertyGraph.NODE_ID])
        return ret

    @staticmethod
    def _drop_edges_not_of_type(graph: nx.Graph, rel: str) -> None:
        """
        Take a graph and remove all edges that aren't of type/Class rel
        :param graph:
        :param rel:
        :return:
        """
        for e in graph.edges(data=True):
            # e is a tuple (source, target, property dict)
            if e[2].get(NetworkXMixin.NETWORKX_LABEL, None) != rel:
                # delete this edge
                graph.remove_edge(e[0], e[1])

    @staticmethod
    def _get_first_neighbors_via(graph: nx.Graph, real_node: int, rel: str) -> List[int]:
        """
        Get a set of integer internal IDs of nodes that are neighbors of this node
        and are connected via a specified relationship type/Class
        :param graph:
        :param node:
        :param rel:
        :return:
        """
        first_neighbors = set(graph.neighbors(real_node))
        # remove first neighbors connected via relationship type/Class that isn't rel
        neighbor_drop_list = list()
        for n in first_neighbors:
            if graph.edges[(real_node, n)].get(NetworkXMixin.NETWORKX_LABEL, None) != rel:
                neighbor_drop_list.append(n)

        return list(first_neighbors.difference(neighbor_drop_list))

    @staticmethod
    def _filter_nodes_by_label(graph: nx.Graph, nodeset: Set[int], node_label: str) -> List[int]:
        """
        Return a new list with only members that have the matching label, in the order the nodes were
        added to the store. Internal IDs are integers given out in increasing order; a set of them iterates
        in an order that also depends on their values, so it changed with how many nodes the process had
        created before (e.g. which tests ran first).
        :param graph:
        :param nodeset:
        :param node_label:
        :return:
        """
        droplist = list()
        for n in nodeset:
            if graph.nodes[n].get(NetworkXMixin.NETWORKX_LABEL, None) != node_label:
                droplist.append(n)
        return sorted(set(nodeset).difference(droplist))

    @staticmethod
    def _collect_nodeids(graph: nx.Graph) -> Set[str]:
        """
        Collect node ids from a NetworkX graph object as a set
        :param graph:
        :return:
        """
        assert isinstance(graph, nx.Graph)
        nodeids = set()
        for n in list(graph.nodes):
            nodeids.add(graph.nodes[n][ABCPropertyGraph.NODE_ID])
        return nodeids