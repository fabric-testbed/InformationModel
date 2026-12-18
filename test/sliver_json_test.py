import json
import unittest

import fim.user as f
from fim.slivers.json import JSONSliver
from fim.graph.abc_property_graph import ABCPropertyGraph


class TupleTests(unittest.TestCase):

    def testNodeAndServiceSlivers(self):
        t = f.ExperimentTopology()
        t.add_node(name='n1', site='RENC')
        t.nodes['n1'].capacities = f.Capacities(core=1)
        c = t.nodes['n1'].add_component(name='c1', ctype=f.ComponentType.SmartNIC, model='ConnectX-6')
        c.interface_list[0].add_child_interface(name="child1", labels=f.Labels(vlan="100"))
        d = ABCPropertyGraph.sliver_to_dict(t.nodes['n1'].get_sliver())
        t.add_node(name='n2', site='RENC')
        t.nodes['n2'].add_component(name='c2', ctype=f.ComponentType.SmartNIC, model='ConnectX-6')
        t.nodes['n2'].add_component(name='c3', ctype=f.ComponentType.NVME, model='P4510')
        t.add_network_service(name='s1', nstype=f.ServiceType.L2Bridge, interfaces=t.interface_list)
        jns = JSONSliver.sliver_to_json(t.nodes['n1'].get_sliver())
        ns1 = JSONSliver.node_sliver_from_json(jns)
        jns = JSONSliver.sliver_to_json(t.nodes['n2'].get_sliver())
        ns2 = JSONSliver.node_sliver_from_json(jns)
        ness = JSONSliver.sliver_to_json(t.network_services['s1'].get_sliver())
        nss1 = JSONSliver.network_service_sliver_from_json(ness)

        self.assertEqual(ns1.capacities.core, 1)
        self.assertEqual(len(ns1.attached_components_info.list_devices()), 1)
        for c in ns1.attached_components_info.list_devices():
            print(c)
            for ns in c.network_service_info.network_services.values():
                for ifs in ns.interface_info.interfaces.values():
                    print(ifs)
                    if "p1" in ifs.get_name():
                        self.assertTrue(ifs.interface_info is not None)
                        for cifs in ifs.interface_info.interfaces.values():
                            print(cifs)

        self.assertEqual(len(ns2.attached_components_info.list_devices()), 2)
        self.assertEqual(len(nss1.interface_info.list_interfaces()), 4)
        inames = [i.resource_name for i in nss1.interface_info.list_interfaces()]
        self.assertTrue('n2-c2-p1' in inames)
        self.assertEqual(ns1.attached_components_info.list_devices()[0].
                         network_service_info.list_services()[0].
                         interface_info.list_interfaces()[0].capacities.bw, 100)





class SliverJsonRoundTripTests(unittest.TestCase):
    """
    A sliver converted to JSON and back keeps its node ids at every level and an absent gateway,
    so JSON can stand in for pickle when slivers are stored or sent.
    """

    @staticmethod
    def interface(name, node_id):
        from fim.slivers.interface_info import InterfaceSliver
        i = InterfaceSliver()
        i.set_name(name)
        i.node_id = node_id
        i.set_type(f.InterfaceType.DedicatedPort)
        i.set_labels(f.Labels(vlan="100", local_name=name))
        return i

    def test_node_sliver_keeps_node_ids(self):
        from fim.slivers.attached_components import ComponentSliver, AttachedComponentsInfo
        from fim.slivers.network_node import NodeSliver
        from fim.slivers.network_service import NetworkServiceSliver, NetworkServiceInfo, NSLayer
        from fim.slivers.interface_info import InterfaceInfo

        n = NodeSliver()
        n.set_name("vm1")
        n.node_id = "node-id"
        n.set_type(f.NodeType.VM)
        n.set_site("RENC")
        n.set_capacity_allocations(f.Capacities(core=4, ram=16))
        c = ComponentSliver()
        c.set_name("nic1")
        c.node_id = "component-id"
        c.set_type(f.ComponentType.SmartNIC)
        c.set_model("ConnectX-6")
        ns = NetworkServiceSliver()
        ns.set_name("nic1-l2ovs")
        ns.node_id = "ns-id"
        ns.set_type(f.ServiceType.OVS)
        ns.set_layer(NSLayer.L2)
        ns.interface_info = InterfaceInfo()
        ns.interface_info.add_interface(self.interface("p1", "interface-id"))
        c.network_service_info = NetworkServiceInfo()
        c.network_service_info.add_network_service(ns)
        n.attached_components_info = AttachedComponentsInfo()
        n.attached_components_info.add_device(c)

        rt = JSONSliver.node_sliver_from_json(JSONSliver.sliver_to_json(n))
        self.assertEqual("node-id", rt.node_id)
        rc = rt.attached_components_info.get_device(name="nic1")
        self.assertEqual("component-id", rc.node_id)
        rns = rc.network_service_info.network_services["nic1-l2ovs"]
        self.assertEqual("ns-id", rns.node_id)
        self.assertEqual("interface-id", rns.interface_info.interfaces["p1"].node_id)
        self.assertIsNone(rns.gateway)

    def test_network_service_sliver_keeps_node_ids_and_gateway(self):
        from fim.slivers.network_service import NetworkServiceSliver, NSLayer
        from fim.slivers.interface_info import InterfaceInfo
        from fim.slivers.gateway import Gateway

        s = NetworkServiceSliver()
        s.set_name("net1")
        s.node_id = "net-id"
        s.set_type(f.ServiceType.FABNetv4)
        s.set_layer(NSLayer.L3)
        s.interface_info = InterfaceInfo()
        s.interface_info.add_interface(self.interface("p1", "interface-id"))

        rt = JSONSliver.network_service_sliver_from_json(JSONSliver.sliver_to_json(s))
        self.assertEqual("net-id", rt.node_id)
        self.assertEqual("interface-id", rt.interface_info.interfaces["p1"].node_id)
        self.assertIsNone(rt.gateway)

        s.set_gateway(Gateway(lab=f.Labels(ipv4_subnet="10.133.1.0/24", ipv4="10.133.1.1")))
        rt = JSONSliver.network_service_sliver_from_json(JSONSliver.sliver_to_json(s))
        self.assertEqual("10.133.1.0/24", rt.gateway.subnet)
        self.assertEqual("10.133.1.1", rt.gateway.gateway)

    def test_sliver_without_node_id_has_no_node_id_key(self):
        from fim.slivers.network_node import NodeSliver
        n = NodeSliver()
        n.set_name("vm1")
        self.assertNotIn(ABCPropertyGraph.NODE_ID, ABCPropertyGraph.sliver_to_dict(n))

    def test_empty_slivers_and_empty_containers_round_trip(self):
        from fim.slivers.attached_components import ComponentSliver, AttachedComponentsInfo
        from fim.slivers.network_node import NodeSliver
        from fim.slivers.network_service import NetworkServiceSliver, NetworkServiceInfo
        from fim.slivers.interface_info import InterfaceSliver, InterfaceInfo

        # A sliver with nothing set, e.g. no name yet
        self.assertIsNone(JSONSliver.node_sliver_from_json(JSONSliver.sliver_to_json(NodeSliver())).get_name())
        self.assertIsNone(JSONSliver.network_service_sliver_from_json(
            JSONSliver.sliver_to_json(NetworkServiceSliver())).get_name())
        self.assertIsNone(ABCPropertyGraph.build_deep_component_sliver_from_dict(
            props=ABCPropertyGraph.sliver_to_dict(ComponentSliver())).get_name())
        self.assertIsNone(ABCPropertyGraph.build_deep_interface_sliver_from_dict(
            props=ABCPropertyGraph.sliver_to_dict(InterfaceSliver())).get_name())

        # A container that is present but empty stays present, so it can still be added to
        n = NodeSliver()
        n.set_name("vm1")
        n.attached_components_info = AttachedComponentsInfo()
        n.network_service_info = NetworkServiceInfo()
        rt = JSONSliver.node_sliver_from_json(JSONSliver.sliver_to_json(n))
        self.assertIsNotNone(rt.attached_components_info)
        self.assertIsNotNone(rt.network_service_info)

        s = NetworkServiceSliver()
        s.set_name("net1")
        s.interface_info = InterfaceInfo()
        self.assertIsNotNone(JSONSliver.network_service_sliver_from_json(JSONSliver.sliver_to_json(s)).interface_info)

        c = ComponentSliver()
        c.set_name("nic1")
        c.network_service_info = NetworkServiceInfo()
        self.assertIsNotNone(ABCPropertyGraph.build_deep_component_sliver_from_dict(
            props=ABCPropertyGraph.sliver_to_dict(c)).network_service_info)

        i = InterfaceSliver()
        i.set_name("p1")
        i.interface_info = InterfaceInfo()
        self.assertIsNotNone(ABCPropertyGraph.build_deep_interface_sliver_from_dict(
            props=ABCPropertyGraph.sliver_to_dict(i)).interface_info)

        # Absent containers stay absent
        self.assertIsNone(JSONSliver.node_sliver_from_json(JSONSliver.sliver_to_json(NodeSliver()))
                          .attached_components_info)
