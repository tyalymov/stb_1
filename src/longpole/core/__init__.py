"""The core of longpole: builds the execution graph of a run and analyses it.

``analyze`` always runs the core, in a fixed order: :func:`.graph.build` turns
the facts of the run into the graph of actions, targets and files, then the
selected plugins add to it, then :func:`.analysis.run` adds what each action
waited for and writes the core sections of the report. The core is not a
plugin: it cannot be selected or left out, and an error in it stops ``analyze``.
"""
