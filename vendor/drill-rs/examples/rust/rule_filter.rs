use drill_rs::filter::{FieldRule, RuleFilter, Template};

struct ConventionalCommit {
    kind: String,
    scope: String,
    description: String,
}

impl Template for ConventionalCommit {
    const PATTERN: &'static str = r"^(?P<kind>\w+)(?:\((?P<scope>[^)]*)\))?:\s*(?P<description>.+)$";

    fn field(&self, field: &str) -> &str {
        match field {
            "kind" => &self.kind,
            "scope" => &self.scope,
            "description" => &self.description,
            _ => unreachable!("unknown field: {field}"),
        }
    }

    fn parse(raw: &str, re: &regex::Regex) -> Option<Self> {
        let caps = re.captures(raw)?;
        Some(Self {
            kind: caps.name("kind")?.as_str().to_string(),
            scope: caps.name("scope").map_or("", |m| m.as_str()).to_string(),
            description: caps.name("description")?.as_str().to_string(),
        })
    }
}

fn main() {
    let filter = RuleFilter::<ConventionalCommit>::new()
        .expect("valid template regex")
        .with_rule("kind", FieldRule::Equals("feat".to_string()))
        .with_rule("scope", FieldRule::NotEmpty)
        .with_rule("description", FieldRule::MinLen(10))
        .with_rule("description", FieldRule::Contains("filter".to_string()));

    let messages = [
        "feat(filter): add rule filter support",
        "fix(filter): handle empty scope",
        "feat: missing scope",
        "feat(ui): short",
        "not a conventional commit",
    ];

    for msg in messages {
        match filter.filter_parse(msg) {
            Some(parsed) => println!(
                "MATCH: {msg:?} -> kind={}, scope={}, description={}",
                parsed.kind, parsed.scope, parsed.description
            ),
            None => println!("SKIP:  {msg:?}"),
        }
    }
}
