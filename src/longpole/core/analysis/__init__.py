"""The analysis steps of the core: one module per report section, plus the schedule.

``schedule`` adds to the graph what each action waited for; the other modules
each read the graph and write one section of the report. For now each step is
still a built-in plugin.
"""
