"""The core of longpole: builds the execution graph of a run and analyses it.

``graph`` turns the facts of the run into the graph of actions, targets and
files; ``analysis`` adds to it what each action waited for and writes the
report sections. For now each part is still a built-in plugin.
"""
