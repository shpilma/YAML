import argparse
import gzip
import os
import subprocess
import sys
import urllib.request
import yaml

MIN_DEPTH = 1
VALID_MODES = ("real", "test")
START_DEPTH = 0
SEPARATOR = ":"
TEST_VERSION = "1.0"
UNKNOWN_VERSION = "?"


class ConfigError(Exception):
    """Exception raised for configuration or data errors."""


def load_yaml(path: str) -> dict:
    """Load YAML configuration from a file."""
    if not os.path.isfile(path):
        raise ConfigError(f"Config file not found: {path}")
    try:
        with open(path, "r", encoding="utf-8") as file:
            config = yaml.safe_load(file)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML format: {exc}")

    if not isinstance(config, dict):
        raise ConfigError("Config root must be a mapping.")
    return config


def validate_str(config: dict, key: str) -> str:
    """Validate that a key exists and is a non-empty string."""
    val = config.get(key)
    if val is None:
        raise ConfigError(f"Missing required parameter: '{key}'")
    if not isinstance(val, str) or not val.strip():
        raise ConfigError(
            f"Parameter '{key}' must be a non-empty string."
        )
    return val


def validate_int(config: dict, key: str, min_val: int) -> int:
    """Validate that a key exists and is an integer >= min_val."""
    val = config.get(key)
    if val is None:
        raise ConfigError(f"Missing required parameter: '{key}'")
    if not isinstance(val, int):
        raise ConfigError(f"Parameter '{key}' must be an integer.")
    if val < min_val:
        raise ConfigError(f"Parameter '{key}' must be >= {min_val}.")
    return val


def validate_config(config: dict) -> dict:
    """Validate all parameters and return a clean dictionary."""
    validated = {}
    validated["package_name"] = validate_str(config, "package_name")
    validated["repo_url"] = validate_str(config, "repo_url")
    
    mode = validate_str(config, "repo_mode")
    if mode not in VALID_MODES:
        raise ConfigError(
            f"Parameter 'repo_mode' must be one of {VALID_MODES}."
        )
    validated["repo_mode"] = mode
    
    validated["package_version"] = validate_str(
        config, "package_version"
    )
    validated["output_filename"] = validate_str(
        config, "output_filename"
    )
    validated["max_depth"] = validate_int(
        config, "max_depth", MIN_DEPTH
    )
    validated["filter_substring"] = config.get("filter_substring", "")
    return validated


def fetch_repo_data(url: str) -> str:
    """Download and decompress the Packages file from the URL."""
    try:
        with urllib.request.urlopen(url) as response:
            raw_data = response.read()
    except Exception as exc:
        raise ConfigError(f"Failed to fetch data from {url}: {exc}")

    if url.endswith(".gz"):
        try:
            raw_data = gzip.decompress(raw_data)
        except Exception as exc:
            raise ConfigError(f"Failed to decompress data: {exc}")

    return raw_data.decode("utf-8", errors="ignore")


def parse_packages_file(content: str) -> list:
    """Parse Debian Packages file into a list of dictionaries."""
    packages = []
    current_pkg = {}
    
    for line in content.splitlines():
        if not line.strip():
            if current_pkg:
                packages.append(current_pkg)
                current_pkg = {}
            continue
        
        if SEPARATOR in line:
            key, val = line.split(SEPARATOR, 1)
            current_pkg[key.strip()] = val.strip()
            
    if current_pkg:
        packages.append(current_pkg)
        
    return packages


def parse_depends_string(depends: str) -> list:
    """Extract package names from a Depends string."""
    dependencies = []
    for dep in depends.split(","):
        dep = dep.strip()
        if not dep:
            continue
        first_alt = dep.split("|")[0].strip()
        if "(" in first_alt:
            first_alt = first_alt.split("(")[0].strip()
        if SEPARATOR in first_alt:
            first_alt = first_alt.split(SEPARATOR)[0].strip()
            
        if first_alt:
            dependencies.append(first_alt)
            
    return dependencies


def build_packages_data(packages: list) -> dict:
    """Convert list of packages into a mapping with versions and deps."""
    packages_data = {}
    for pkg in packages:
        name = pkg.get("Package")
        if name:
            version = pkg.get("Version", UNKNOWN_VERSION)
            depends = pkg.get("Depends", "")
            packages_data[name] = {
                "version": version,
                "deps": parse_depends_string(depends)
            }
    return packages_data


def load_test_repo(path: str) -> dict:
    """Load test repository from a local text file."""
    graph = {}
    try:
        with open(path, "r", encoding="utf-8") as file:
            for line in file:
                line = line.strip()
                if not line:
                    continue
                if SEPARATOR in line:
                    pkg, deps = line.split(SEPARATOR, 1)
                    pkg_name = pkg.strip()
                    graph[pkg_name] = {
                        "version": TEST_VERSION,
                        "deps": deps.strip().split()
                    }
    except FileNotFoundError:
        raise ConfigError(f"Test repo file not found: {path}")
    return graph


def build_dependency_graph(root_pkg: str, max_depth: int,
                           filter_str: str, packages_data: dict) -> dict:
    """Build forward dependency graph using iterative DFS."""
    graph = {}
    min_depths = {root_pkg: START_DEPTH}
    stack = [(root_pkg, START_DEPTH)]

    while stack:
        current_pkg, depth = stack.pop()
        
        if depth > max_depth:
            continue
        
        if current_pkg not in graph:
            info = packages_data.get(current_pkg, {"deps": []})
            graph[current_pkg] = info.get("deps", [])
        
        for dep in graph[current_pkg]:
            if filter_str and filter_str in dep:
                continue
            new_depth = depth + 1
            if dep not in min_depths or new_depth < min_depths[dep]:
                min_depths[dep] = new_depth
                stack.append((dep, new_depth))
                
    return graph


def build_reverse_graph(graph: dict) -> dict:
    """Invert the dependency graph to find reverse edges."""
    reverse_graph = {}
    for pkg, deps in graph.items():
        for dep in deps:
            if dep not in reverse_graph:
                reverse_graph[dep] = []
            reverse_graph[dep].append(pkg)
    return reverse_graph


def build_reverse_deps(root_pkg: str, max_depth: int,
                       filter_str: str, reverse_graph: dict) -> dict:
    """Build reverse dependency graph using iterative DFS."""
    result = {}
    min_depths = {root_pkg: START_DEPTH}
    stack = [(root_pkg, START_DEPTH)]

    while stack:
        current_pkg, depth = stack.pop()
        
        if depth > max_depth:
            continue
        
        if current_pkg not in result:
            result[current_pkg] = reverse_graph.get(current_pkg, [])
        
        for parent in result[current_pkg]:
            if filter_str and filter_str in parent:
                continue
            new_depth = depth + 1
            if parent not in min_depths or new_depth < min_depths[parent]:
                min_depths[parent] = new_depth
                stack.append((parent, new_depth))
                
    return result


def generate_plantuml(graph: dict, packages_data: dict) -> str:
    """Generate PlantUML text representation of the graph."""
    lines = ["@startuml", "skinparam componentStyle rectangle"]
    for pkg, deps in graph.items():
        pkg_ver = packages_data.get(pkg, {}).get(
            "version", UNKNOWN_VERSION
        )
        pkg_label = f"{pkg} : {pkg_ver}"
        
        if not deps:
            lines.append(f"[{pkg_label}]")
            
        for dep in deps:
            dep_ver = packages_data.get(dep, {}).get(
                "version", UNKNOWN_VERSION
            )
            dep_label = f"{dep} : {dep_ver}"
            lines.append(f"[{pkg_label}] --> [{dep_label}]")
            
    lines.append("@enduml")
    return "\n".join(lines)


def save_image(puml_content: str, filename: str) -> None:
    """Save PlantUML text and try to render it as PNG."""
    base_name = os.path.splitext(filename)[0]
    puml_file = f"{base_name}.puml"
    
    with open(puml_file, "w", encoding="utf-8") as file:
        file.write(puml_content)
        
    print(f"PlantUML code saved to {puml_file}")
    
    try:
        subprocess.run(
            ["plantuml", "-tpng", puml_file],
            check=True, capture_output=True
        )
        print(f"Image successfully rendered to {filename}")
    except Exception:
        print(f"Warning: Could not render {filename}.")
        print("Ensure PlantUML is installed and added to PATH.")
        print(f"You can render manually: plantuml -tpng {puml_file}")


def print_parameters(params: dict) -> None:
    """Print parameters in key-value format."""
    print("=== Configuration Parameters ===")
    for key, value in params.items():
        print(f"{key}: {value}")
    print("=================================")


def get_data(config: dict) -> dict:
    """Load package data based on config mode."""
    if config["repo_mode"] == "real":
        raw_data = fetch_repo_data(config["repo_url"])
        packages = parse_packages_file(raw_data)
        return build_packages_data(packages)
    return load_test_repo(config["repo_url"])


def get_target_graph(config: dict, reverse: bool,
                     packages_data: dict) -> dict:
    """Build either forward or reverse dependency graph."""
    forward = build_dependency_graph(
        config["package_name"],
        config["max_depth"],
        config["filter_substring"],
        packages_data
    )
    if reverse:
        rev_graph = build_reverse_graph(forward)
        return build_reverse_deps(
            config["package_name"],
            config["max_depth"],
            config["filter_substring"],
            rev_graph
        )
    return forward


def process_visualization(config: dict, reverse: bool) -> None:
    """Load data, build graph, and save visualization."""
    packages_data = get_data(config)
    graph = get_target_graph(config, reverse, packages_data)
    puml_code = generate_plantuml(graph, packages_data)
    save_image(puml_code, config["output_filename"])


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Dependency graph visualizer. Stage 5."
    )
    parser.add_argument(
        "-c", "--config", required=True,
        help="Path to YAML configuration file"
    )
    parser.add_argument(
        "-r", "--reverse", action="store_true",
        help="Output reverse dependencies instead of forward"
    )
    return parser.parse_args()


def main() -> None:
    """Main entry point."""
    args = parse_args()
    try:
        raw_config = load_yaml(args.config)
        valid_config = validate_config(raw_config)
        print_parameters(valid_config)
        process_visualization(valid_config, args.reverse)
    except ConfigError as err:
        print(f"Error: {err}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()