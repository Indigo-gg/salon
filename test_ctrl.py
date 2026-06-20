import json
import os
import sys

from src.config import SalonConfig, AgendaConfig
from src.core.agenda_graph import AgendaGraph, AgendaNode, AgendaStage, ExplorationStrategy, NodeStatus

class MockDimension:
    def switch_to_next(self, r): pass
    def advance_round(self, r): pass
    def check_switch_needed(self, *args): return False, ""
    def check_elevation_needed(self): return False, ""
    def get_uncovered_dimensions(self): return []
    def is_current_covered(self): return False

class MockScheduling:
    def get_latest_novelty(self): return 1.0
    speeches_since_novel = 0
    consecutive_silence = []

class MockSessionController:
    def __init__(self):
        self.config = SalonConfig()
        self.agenda_graph = AgendaGraph(
            topic="", core_question="", current_node_id="dim_a_q1",
            exploration_strategy=ExplorationStrategy.ADAPTIVE
        )
        self.agenda_graph.stages = [
            AgendaStage(id="dim_a", label="a", core_question="a", nodes=["dim_a_q1"])
        ]
        self.agenda_graph.nodes = {
            "dim_a_q1": AgendaNode(id="dim_a_q1", question="Q1", status=NodeStatus.ACTIVE, rounds_discussed=4, parent_stage="dim_a"),
            "dim_c_q1": AgendaNode(id="dim_c_q1", question="Q3", status=NodeStatus.UNDISCUSSED, rounds_discussed=0, parent_stage="dim_c")
        }
        self.dimension = MockDimension()
        self.scheduling = MockScheduling()

    def _check_agenda_switch(self, round_num, anchor_quality, novelty, speeches_since_novel):
        current_node = self.agenda_graph.get_current_node()
        if not current_node:
            return False, ""
        agenda_cfg = self.config.agenda
        if current_node.rounds_discussed >= agenda_cfg.max_rounds_per_node:
            return True, f"问题已讨论 {current_node.rounds_discussed} 轮"
        return False, ""

ctrl = MockSessionController()
switch, reason = ctrl._check_agenda_switch(5, "unknown", 1.0, 0)
print("switch:", switch)
if switch:
    next_node = ctrl.agenda_graph.get_next_node()
    print("next_node:", next_node)
    if next_node:
        ctrl.agenda_graph.advance_node(next_node.id)
        print("advanced to:", ctrl.agenda_graph.current_node_id)
