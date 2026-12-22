@echo off
python "D:\code\python\file_sorter\file_sorter.py" "%~f0" %*
pause
exit /b

# ---------------------------------------------------------------------------
# Copy this file into any folder, rename it, edit the settings below, then
# double-click it. It shows what it will do and asks y/n before touching
# anything. Drop folders onto it to run the same rules on those instead.
# Undo the last run with undo.bat in D:\code\python\file_sorter\.
#
# Everything below 'exit /b' is TOML. Lines starting with # are comments.
# Write patterns in 'single quotes': backslashes are then taken literally.
# A pattern containing a ' goes in '''triple single quotes'''.
# Patterns are Python regular expressions, matched against the file name
# WITHOUT its extension, so the extension is never renamed by accident.
# ---------------------------------------------------------------------------

# Folder to work on. '.' means the folder this file is in. Can be a list:
# folder = ['D:\Scans', 'E:\Scans']
folder = '.'

# Also go into subfolders. Off: only files directly in the folder.
recursive = false

# Only touch these file types. Leave empty to touch every file.
extensions = []

# File names to leave alone (wildcards allowed, case does not matter).
exclude = ['*.bat', '*.toml']

# Show the plan and ask y/n first (Enter means no). false applies straight away.
confirm = true

# When a new name is already taken: 'skip' leaves the file alone,
# 'number' adds _1, _2, ... to the new name.
on_conflict = 'skip'

# ---------------------------------------------------------------- renaming
# Steps run top to bottom, each on the result of the one before.
# Delete the ones you don't want. Each step can carry its own
# extensions = ['.csv'] to apply only to those types.
# Adding a prefix/suffix that is already there does nothing, so running
# the file twice is safe.

# [[rename]]
# clock = '12h-to-24h'                 # "2026-07-23 1-01-03 PM" -> "2026-07-23 13-01-03"

# [[rename]]
# find = '_final$'                     # regex; \1 or \g<name> reuse what it captured
# replace = ''
# ignore_case = true

# [[rename]]
# strip_prefix = 'Export - '

# [[rename]]
# add_prefix = 'Scan - '

# [[rename]]
# strip_suffix = ' (1)'

# [[rename]]
# add_suffix = ' [raw]'

# ----------------------------------------------------------------- sorting
# Moves each file into a subfolder worked out from its (renamed) name.
# Delete this whole section to only rename.
#
# match:  a regex; each (?P<name>...) group becomes a {name} you can use below.
# into:   the subfolder, relative to 'folder'. Use / for nesting.
#         Also available: {ext} and {modified:%Y-%m} (the file's modified date,
#         any strftime format), even without a group.
# unmatched: folder for files the pattern doesn't fit. '' leaves them in place.

# [sort]
# match = '^(?P<sample>.+) - (?P<year>\d{4})-(?P<month>\d{2})'
# into = '{sample}/{year}-{month}'
# unmatched = ''
# ignore_case = false
# extensions = ['.csv']                # sort only these; others are still renamed

# Tidying applied to every captured value before it becomes a folder name,
# in this order. Characters Windows forbids are always replaced with _.
# [sort.clean]
# remove = ['Draft', '(copy)']         # exact text, case matters
# replace = [['\s*-\s*$', '']]          # regex pairs: ['pattern', 'with']
# title_case = true                    # "buffer blank" -> "Buffer Blank"
# keep_upper = ['PH', 'QC']            # words title_case leaves in capitals
