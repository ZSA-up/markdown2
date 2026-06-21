"""Scheduling Domain Knowledge Graph - AutoGraph extension with domain-specific validation.

Provides confidence validation, Graham notation verification, and standard benchmark
checking for production scheduling papers.
"""

import json
import re
import logging
from pathlib import Path
from typing import Any, Dict, List, Tuple

from pydantic import BaseModel
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel

from .graph import AutoGraph

logger = logging.getLogger(__name__)

# Standard Benchmark name patterns
STANDARD_BENCHMARKS = re.compile(
    r"^(LA\d+|TA\d+|ORB\d+|DMU\d+|MK\d+|SFJS\d+|MFJS\d+|FT\d+|ABZ\d+|YN\d+)$",
    re.IGNORECASE,
)

# Graham notation pattern: alpha|beta|gamma
# Supports letters, parentheses, underscores, hyphens, asterisks, plus signs
GRAHAM_PATTERN = re.compile(r"^[A-Za-z\(\)\_\*\+\-]+(?:\|[A-Za-z\(\)\_\*\+\-]*){2}$")


class AutoSchedulingGraph(AutoGraph):
    """AutoSchedulingGraph - Scheduling domain knowledge graph extractor.

    Extends AutoGraph with scheduling-domain specific post-processing:
    1. Dual-track confidence validation (anchor + pattern)
    2. Graham three-field notation format verification
    3. Standard benchmark library validation
    4. Standardized output format (entities/relations instead of nodes/edges)
    """

    def _run_confidence_validation(self, raw_text: str) -> None:
        """Run confidence validation on all nodes in memory."""
        validated_nodes = []
        for node in self.nodes:
            node_dict = node.model_dump()
            validated_dict = self._validate_confidence(node_dict, raw_text)
            validated_nodes.append(type(node)(**validated_dict))

        self._node_memory.clear()
        if validated_nodes:
            self._node_memory.add(validated_nodes)

        low_conf = [
            n for n in self.nodes if getattr(n, "confidence", 0.5) < 0.5
        ]
        if low_conf:
            logger.warning(
                "Confidence validation: %d low-confidence entities out of %d total",
                len(low_conf),
                len(self.nodes),
            )

    def parse(self, text: str) -> "AutoSchedulingGraph":
        """Parse text and perform scheduling-domain post-processing validation.

        Args:
            text: Input paper text.

        Returns:
            AutoSchedulingGraph instance with validated nodes and edges.
        """
        result = super().parse(text)
        result._raw_text = text
        result._run_confidence_validation(text)
        return result

    def feed_text(self, text: str) -> "AutoSchedulingGraph":
        """Feed text into the current instance with validation."""
        result = super().feed_text(text)
        raw_text = getattr(self, "_raw_text", "")
        if raw_text:
            self._run_confidence_validation(raw_text)
        else:
            self._run_confidence_validation(text)
            self._raw_text = text
        return result

    def _validate_confidence(self, entity: dict, raw_text: str) -> dict:
        """Dual-track confidence validation for extracted entities.

        A. Anchor score: evidence_sentence presence in raw text
        B. Pattern score: domain-specific schema compliance
        """
        name = entity.get("name", "")
        etype = entity.get("type", "")
        confidence = entity.get("confidence", 0.5)
        evidence = entity.get("evidence_sentence", "")

        # A. Anchor score
        anchor_score = 0.0
        if evidence and evidence.strip():
            if evidence.strip() in raw_text:
                anchor_score = 1.0
                logger.debug(
                    "Confidence [%s] '%s': exact match, anchor=1.0", etype, name
                )
            else:
                snippet = evidence.strip()[:30]
                if snippet in raw_text:
                    anchor_score = 0.8
                    logger.debug(
                        "Confidence [%s] '%s': snippet match, anchor=0.8",
                        etype,
                        name,
                    )
                else:
                    anchor_score = 0.3
                    logger.debug(
                        "Confidence [%s] '%s': no match, anchor=0.3", etype, name
                    )
        else:
            logger.debug(
                "Confidence [%s] '%s': no evidence, anchor=0.0", etype, name
            )

        # B. Pattern score
        pattern_score = 1.0
        if etype == "Problem":
            abg = entity.get("alpha_beta_gamma", "")
            if abg:
                if GRAHAM_PATTERN.match(abg):
                    pattern_score = 1.0
                else:
                    pattern_score = 0.5
                    logger.info(
                        "Confidence [Problem] '%s': invalid Graham notation '%s'",
                        name,
                        abg,
                    )
            else:
                pattern_score = 0.3
                logger.info(
                    "Confidence [Problem] '%s': missing Graham notation", name
                )

        elif etype == "Benchmark":
            if STANDARD_BENCHMARKS.match(name):
                pattern_score = 1.0
            elif "non-standard" in name.lower():
                pattern_score = 0.5
                logger.info("Confidence [Benchmark] '%s': marked non-standard", name)
            else:
                pattern_score = 0.3
                logger.info("Confidence [Benchmark] '%s': non-standard name", name)

        elif etype == "Algorithm":
            if not entity.get("core_mechanism"):
                pattern_score = 0.5
                logger.info(
                    "Confidence [Algorithm] '%s': missing core_mechanism", name
                )
            if not entity.get("search_mechanism"):
                pattern_score = min(pattern_score, 0.7)
                logger.info(
                    "Confidence [Algorithm] '%s': missing search_mechanism", name
                )

        validated_confidence = min(confidence, (anchor_score + pattern_score) / 2)
        entity["confidence"] = round(validated_confidence, 2)
        entity["confidence_detail"] = {
            "anchor_score": anchor_score,
            "pattern_score": pattern_score,
            "original_confidence": confidence,
        }

        logger.info(
            "Validated [%s] '%s': %.2f -> %.2f (anchor=%.2f, pattern=%.2f)",
            etype,
            name,
            confidence,
            validated_confidence,
            anchor_score,
            pattern_score,
        )
        return entity

    def dump_data(self, file_path: str | Path) -> None:
        """Save knowledge data in standardized scheduling format.

        Overrides parent to output {entities, relations} instead of {nodes, edges}.
        """
        path = Path(file_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        export_data = {
            "entities": [n.model_dump() for n in self.nodes],
            "relations": [e.model_dump() for e in self.edges],
        }

        with open(path, "w", encoding="utf-8") as f:
            json.dump(export_data, f, indent=2, ensure_ascii=False, default=str)

    def load_data(self, file_path: str | Path) -> None:
        """Load data from standardized scheduling format.

        Supports both {entities, relations} and {nodes, edges} formats.
        """
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"Data file not found: {path}")

        with open(path, "r", encoding="utf-8") as f:
            raw_data = json.load(f)

        # Normalize keys: accept entities/nodes and relations/edges
        nodes_data = raw_data.get("entities", raw_data.get("nodes", []))
        edges_data = raw_data.get("relations", raw_data.get("edges", []))

        # Validate and set state
        validated = self.graph_schema(nodes=nodes_data, edges=edges_data)
        self._set_data_state(validated)

    def to_standard_dict(self) -> Dict[str, Any]:
        """Export current graph as standardized scheduling domain dict.

        Returns:
            Dict with keys: entities, relations, stats
        """
        entities = [n.model_dump() for n in self.nodes]
        relations = [e.model_dump() for e in self.edges]
        low_conf = [e for e in entities if e.get("confidence", 0) < 0.5]

        type_counts: Dict[str, int] = {}
        for e in entities:
            t = e.get("type", "Unknown")
            type_counts[t] = type_counts.get(t, 0) + 1

        return {
            "entities": entities,
            "relations": relations,
            "stats": {
                "total_entities": len(entities),
                "total_relations": len(relations),
                "low_confidence_count": len(low_conf),
                "entities_by_type": type_counts,
            },
        }
