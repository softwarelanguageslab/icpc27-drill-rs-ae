"""Example of using RuleFilter and FieldRule from Python."""

import drill_rs


def main() -> None:
    rf = (
        drill_rs.RuleFilter(
            r"^(?P<kind>\w+)(?:\((?P<scope>[^)]*)\))?:\s*(?P<description>.+)$"
        )
        .with_rule("kind", drill_rs.FieldRule.equals("feat"))
        .with_rule("scope", drill_rs.FieldRule.not_empty())
        .with_rule("description", drill_rs.FieldRule.min_len(10))
        .with_rule("description", drill_rs.FieldRule.contains("filter"))
    )

    messages = [
        "feat(filter): add rule filter support",
        "fix(filter): handle empty scope",
        "feat: missing scope",
        "feat(ui): short",
        "not a conventional commit",
    ]

    for msg in messages:
        parsed = rf.filter_parse(msg)
        if parsed is not None:
            print(f"MATCH: {msg!r} -> {parsed}")
        else:
            print(f"SKIP:  {msg!r}")


if __name__ == "__main__":
    main()
