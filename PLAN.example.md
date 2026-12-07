# Plan: add CSV export

<!-- Example plan. Copy it to PLAN.md, or point AGENT_PLAN_FILE at your own file.

     Format the hook understands:
       - each step is a checkbox:  "- [ ]" open, "- [x]" finished
       - a "Needs:" line under a step says what the step depends on from
         earlier work; before a compaction the hook hands the Needs lines of
         all open steps to the summarizer
     Everything else in the file is free text. -->

- [x] 1. Define the export data model
  - Produces: `ExportRow` dataclass in `src/export/model.py`
- [ ] 2. Implement the CSV writer
  - Needs: field names and types of `ExportRow`; the delimiter and quoting decision made in step 1
- [ ] 3. Add the `export` command to the CLI
  - Needs: public function names of the CSV writer; exit codes agreed in step 2
- [ ] 4. Write the user guide page
  - Needs: final CLI flags and defaults from step 3; terms used in the docstrings ("export row", "delimiter")
- [ ] 5. Update the API reference and the changelog
  - Needs: list of public symbols added in steps 1 to 3
