"""Pydantic models every LLM output must match (AI workflow tech -> LLM gateway LLD)."""

from bluescholar.ai.schemas.grade_suggestion import CriterionAward, Deduction, GradeSuggestion
from bluescholar.ai.schemas.mapping_suggestion import MappingSuggestion, SheetMapping
from bluescholar.ai.schemas.page_class import PageClass
from bluescholar.ai.schemas.question_tree import ChoiceGroupNode, QuestionNode, QuestionTree
from bluescholar.ai.schemas.rubric import Rubric, RubricCriterion, RubricDeduction

__all__ = [
    "ChoiceGroupNode", "CriterionAward", "Deduction", "GradeSuggestion", "MappingSuggestion", "PageClass",
    "QuestionNode", "QuestionTree", "Rubric", "RubricCriterion", "RubricDeduction", "SheetMapping",
]
