"""One expression shared by the optional PostgreSQL index and Activity reads."""

import re

# Only rule out plain ASCII rows. JSON escapes can split a literal substring,
# Unicode folds can expand it, and answers and retired labels can be replaced
# on read. Keep all such rows in a searchable sentinel bucket.
EXPRESSION = r"""(CASE WHEN action IN ('decide', 'source-event')
    OR note LIKE 'Updated the path for TaskNote · %'
    OR position(chr(92) in context) > 0
    OR octet_length(note) <> length(note)
    OR octet_length(context) <> length(context)
    THEN 'recheck' ELSE lower((note || ' ' || context) COLLATE "C") END)"""


def candidates(needle):
    # One necessary literal is enough. The normal renderer still checks every
    # field, applies Unicode casefold and constructs the original highlights.
    literal = max(re.findall("[a-z0-9]{3,}", needle or ""), key=len, default="")
    if not literal:
        return "", ()
    expr = re.sub(r"\b(action|note|context)\b", r"events.\1", EXPRESSION)
    return f" AND ({expr} = 'recheck' OR {expr} LIKE ?)", (f"%{literal}%",)
