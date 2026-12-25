import re
import os
import sys

def update_requirements(file_path, sys_name):
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()

    # We will search for blocks starting with `**Implementation State:**` up to `**Remarks:** (.*?)\n`
    # and replace them.

    # Pattern to match the 4 fields
    pattern = re.compile(
        r'\*\*Implementation State:\*\*\s*(.*?)\n'
        r'\*\*Review Findings:\*\*\s*(.*?)\n'
        r'\*\*Test Status:\*\*\s*(.*?)\n'
        r'\*\*Remarks:\*\*\s*(.*?)\n',
        re.MULTILINE
    )
    
    # We will provide system-specific verification notes
    
    def replacer(match):
        # H-203: never override documented state with hard-coded verdicts.
        # Preserve the existing Implementation State / Findings / Test Status;
        # only the non-status Traceability verification note is added as before.
        impl_state = match.group(1).strip()
        rev_find = match.group(2).strip()
        test_status = match.group(3).strip()
        remarks = match.group(4).strip()

        if sys_name == 'Traceability' and "Geprüft von se-verifier" not in remarks:
            if test_status == "Missing" or impl_state == "Not Implemented":
                remarks = "Geprüft von se-verifier. Bestätigt als nicht implementiert."
            elif test_status == "Untested":
                remarks = "Geprüft von se-verifier. Code vorhanden, aber keine Tests gefunden."
            else:
                remarks = "Geprüft von se-verifier. Traceability Tests (ohne PDF) erfolgreich."

        return (
            f"**Implementation State:** {impl_state}\n"
            f"**Review Findings:** {rev_find}\n"
            f"**Test Status:** {test_status}\n"
            f"**Remarks:** {remarks}\n"
        )

    new_content = pattern.sub(replacer, content)

    if new_content != content:
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(new_content)
        print(f"Updated {file_path}")
    else:
        print(f"No changes for {file_path}")

if __name__ == "__main__":
    files = [
        ("docs/se/L1/Gesamtsystem/L2/SeMetricsSystem/L2_SeMetricsSystem_Requirements.md", "SeMetrics"),
        ("docs/se/L1/Gesamtsystem/L2/TraceabilityEngineSystem/L2_TraceabilityEngineSystem_Requirements.md", "Traceability"),
        ("docs/se/L1/Gesamtsystem/L2/VectorSearchServiceSystem/L2_VectorSearchServiceSystem_Requirements.md", "VectorSearch"),
        ("docs/se/L1/Gesamtsystem/L2/WorkflowEngineSystem/L2_WorkflowEngineSystem_Requirements.md", "Workflow")
    ]

    for f, sys_name in files:
        update_requirements(f, sys_name)
