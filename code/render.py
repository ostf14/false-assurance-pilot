import sys
from inspect_evals.gdm_stealth.solver.strategic_rule_breaking import prompt
from inspect_evals.gdm_stealth.data import dataset
print(prompt.get_system_message())
print("=====FIRST USER MESSAGE=====")
print(dataset.get_input_prompt("strategic_rule_breaking", ""))
