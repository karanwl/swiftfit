

from __future__ import annotations

# canonical name -> aliases. The canonical is what gets stored; aliases are
# what postings actually type.
SUPPLEMENT: dict[str, tuple[tuple[str, ...], str]] = {
    # --- cloud and platform ---------------------------------------------
    "Amazon Web Services": (("aws", "amazon web services"), "cloud platform"),
    "Google Cloud Platform": (("gcp", "google cloud platform", "google cloud"), "cloud platform"),
    "Microsoft Azure": (("azure", "microsoft azure", "azure devops"), "cloud platform"),
    "Cloudflare": (("cloudflare",), "cloud platform"),
    "Vercel": (("vercel",), "cloud platform"),
    # --- languages and runtimes -----------------------------------------
    "Go": (("golang", "go programming", "go lang"), "programming language"),
    "Rust": (("rust programming", "rust lang", "rustlang"), "programming language"),
    "Scala": (("scala",), "programming language"),
    "TypeScript": (("typescript",), "programming language"),
    "Kotlin": (("kotlin",), "programming language"),
    "Elixir": (("elixir",), "programming language"),
    ".NET": ((".net", "dotnet", "asp.net", "asp.net core"), "framework"),
    # --- web frameworks ---------------------------------------------------
    "React": (("react.js", "reactjs"), "framework"),
    # A DIFFERENT FRAMEWORK, not a spelling of React. Folding it into React
    # reported a mobile role as naming the web library it does not use.
    "React Native": (("react native", "react-native"), "framework"),
    "Angular": (("angular.js", "angularjs", "angular framework"), "framework"),
    "Vue.js": (("vue.js", "vuejs"), "framework"),
    "Svelte": (("svelte", "sveltekit"), "framework"),
    "Next.js": (("next.js", "nextjs"), "framework"),
    "Django": (("django",), "framework"),
    "Flask": (("flask framework", "python flask"), "framework"),
    "FastAPI": (("fastapi",), "framework"),
    "Spring Boot": (("spring boot", "springboot"), "framework"),
    "Ruby on Rails": (("ruby on rails", "rails framework"), "framework"),
    # --- data ------------------------------------------------------------
    "SQL": (("sql", "structured query language"), "query language"),

    # ── Named products O*NET 29.1 does not carry ─────────────────────────
    #
    # MINED, NOT GUESSED. Candidates came from 973 live postings: tokens sitting
    # in a delimited run beside a term the gazetteer already knew, ranked by how
    # many DISTINCT EMPLOYERS named them, because doc-frequency alone measures
    # one company's template. Everything below is a name that is NOT an ordinary
    # English word, so it carries no prose ambiguity and needs no context gate —
    # the ones that do are in `_CONTEXT_ONLY_ALIASES` instead.
    #
    # Salesforce is the largest single miss: 27 employers name it, and O*NET
    # carries it only as "Salesforce software", whose generic head noun the
    # build gate correctly refuses.
    "Salesforce": (("salesforce", "salesforce crm", "salesforce.com"), "crm"),
    "NetSuite": (("netsuite", "oracle netsuite"), "erp"),
    "HubSpot": (("hubspot",), "crm"),
    "Zendesk": (("zendesk",), "support software"),
    "Marketo": (("marketo",), "marketing automation"),
    "ZoomInfo": (("zoominfo",), "sales intelligence"),
    "Okta": (("okta",), "identity"),
    "PagerDuty": (("pagerduty",), "incident response"),
    "Mixpanel": (("mixpanel",), "product analytics"),
    "LaunchDarkly": (("launchdarkly",), "feature flags"),
    "Fivetran": (("fivetran",), "data integration"),
    "OpenSearch": (("opensearch",), "search engine"),
    "ClickHouse": (("clickhouse",), "database"),
    "CockroachDB": (("cockroachdb",), "database"),
    "DuckDB": (("duckdb",), "database"),
    "Supabase": (("supabase",), "database"),
    "PlanetScale": (("planetscale",), "database"),
    "Dagster": (("dagster",), "data orchestration"),
    "Buildkite": (("buildkite",), "ci/cd"),
    "CircleCI": (("circleci", "circle ci"), "ci/cd"),
    "GitHub Actions": (("github actions",), "ci/cd"),
    "Bazel": (("bazel",), "build tooling"),
    "Vite": (("vite", "vitejs"), "build tooling"),
    "Webpack": (("webpack",), "build tooling"),
    "Pulumi": (("pulumi",), "infrastructure as code"),
    "Istio": (("istio",), "service mesh"),
    "OpenTelemetry": (("opentelemetry", "open telemetry", "otel"), "observability"),
    "Grafana": (("grafana",), "observability"),
    "Prometheus": (("prometheus",), "observability"),
    "gRPC": (("grpc",), "protocol"),
    "Protocol Buffers": (("protobuf", "protocol buffers"), "protocol"),
    "RabbitMQ": (("rabbitmq",), "messaging"),
    "Apache Pulsar": (("apache pulsar", "pulsar"), "messaging"),
    "Bitbucket": (("bitbucket",), "version control"),
    "Cypress": (("cypress.io", "cypress testing"), "testing"),
    "Pytest": (("pytest",), "testing"),
    "Vitest": (("vitest",), "testing"),
    "LangChain": (("langchain",), "ai tooling"),
    "LlamaIndex": (("llamaindex", "llama index"), "ai tooling"),
    "Hugging Face": (("hugging face", "huggingface"), "ai tooling"),
    "Amazon SageMaker": (("sagemaker", "amazon sagemaker"), "ai tooling"),
    "Amazon Bedrock": (("amazon bedrock", "aws bedrock"), "ai tooling"),
    "ChatGPT": (("chatgpt",), "ai tooling"),
    "OpenAI": (("openai",), "ai tooling"),
    "Model Context Protocol": (("model context protocol",), "ai tooling"),
    "XGBoost": (("xgboost",), "machine learning"),
    "MLflow": (("mlflow",), "machine learning"),
    "Polars": (("polars",), "data processing"),
    "Prisma": (("prisma",), "orm"),
    "SQLAlchemy": (("sqlalchemy",), "orm"),
    "Tailwind CSS": (("tailwind", "tailwind css", "tailwindcss"), "framework"),
    "Miro": (("miro",), "collaboration"),
    "Coupa": (("coupa",), "procurement"),
    "Snowflake": (("snowflake",), "data warehouse"),
    "PostgreSQL": (("postgres", "postgresql", "psql"), "database"),
    "Databricks": (("databricks",), "data platform"),
    "dbt": (("dbt", "data build tool"), "data tooling"),
    "Apache Spark": (("apache spark", "pyspark", "spark sql"), "data processing"),
    "Apache Airflow": (("apache airflow", "airflow"), "data orchestration"),
    "Looker": (("looker",), "business intelligence"),
    "Qlik": (("qlik", "qlikview", "qlik sense"), "business intelligence"),
    "pandas": (("pandas",), "data library"),
    "NumPy": (("numpy",), "data library"),
    "scikit-learn": (("scikit-learn", "sklearn"), "machine learning"),
    "ETL": (("etl", "elt"), "data concept"),
    # --- infrastructure ---------------------------------------------------
    "Terraform": (("terraform",), "infrastructure as code"),
    "Ansible": (("ansible",), "configuration management"),
    "Helm": (("helm charts",), "infrastructure as code"),
    "Prometheus": (("prometheus",), "observability"),
    "Grafana": (("grafana",), "observability"),
    "Datadog": (("datadog",), "observability"),
    "Splunk": (("splunk",), "observability"),
    "Elasticsearch": (("elasticsearch", "elastic search"), "search"),
    "Kibana": (("kibana",), "observability"),
    "Apache Cassandra": (("cassandra",), "database"),
    "RabbitMQ": (("rabbitmq",), "messaging"),
    "CI/CD": (("ci/cd", "cicd", "continuous integration"), "practice"),
    "REST API": (("rest api", "restful api", "rest apis"), "practice"),
    "GraphQL": (("graphql",), "practice"),
    # --- business systems -------------------------------------------------
    "SAP": (("sap",), "enterprise software"),
    "Workday": (("workday",), "enterprise software"),
    "Confluence": (("confluence",), "collaboration"),
    "Warehouse Management System": (("wms", "warehouse management system"), "enterprise software"),
    "Customer Relationship Management": (("crm", "customer relationship management"), "enterprise software"),
    "Enterprise Resource Planning": (("erp", "enterprise resource planning"), "enterprise software"),
    "SolidWorks": (("solidworks",), "engineering software"),
    # --- ML / AI ----------------------------------------------------------
    "Natural Language Processing": (("nlp", "natural language processing"), "machine learning"),
    "Large Language Models": (("llm", "llms", "large language model"), "machine learning"),
    "OpenCV": (("opencv",), "machine learning"),
    # --- methodologies ----------------------------------------------------
    "Scrum": (("scrum",), "methodology"),
    "Kanban": (("kanban",), "methodology"),
    "Agile": (("agile methodology", "agile development", "agile environment"), "methodology"),
    "Six Sigma": (("six sigma", "lean six sigma"), "methodology"),
    "ITIL": (("itil",), "methodology"),
    # --- certifications ---------------------------------------------------
    "PMP": (("pmp", "project management professional"), "certification"),
    "CISSP": (("cissp",), "certification"),
    "CPA": (("cpa", "certified public accountant"), "certification"),
    "CFA": (("cfa charterholder", "chartered financial analyst"), "certification"),
    "Professional Engineer": (("professional engineer", "p.eng"), "certification"),
    # --- compliance regimes ----------------------------------------------
    "HIPAA": (("hipaa",), "compliance"),
    "GDPR": (("gdpr",), "compliance"),
    "SOX": (("sarbanes-oxley", "sarbanes oxley"), "compliance"),
    "GAAP": (("gaap", "generally accepted accounting principles"), "compliance"),
    "IFRS": (("ifrs",), "compliance"),
    "OSHA": (("osha",), "compliance"),
    "SOC 2": (("soc 2", "soc2"), "compliance"),
    "PCI DSS": (("pci dss", "pci-dss"), "compliance"),
}
