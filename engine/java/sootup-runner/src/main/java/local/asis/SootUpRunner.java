package local.asis;

import java.io.File;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.stream.Collectors;

import sootup.callgraph.CallGraph;
import sootup.callgraph.ClassHierarchyAnalysisAlgorithm;
import sootup.core.inputlocation.AnalysisInputLocation;
import sootup.core.signatures.MethodSignature;
import sootup.core.types.ClassType;
import sootup.java.bytecode.frontend.inputlocation.JavaClassPathAnalysisInputLocation;
import sootup.java.core.JavaSootClass;
import sootup.java.core.JavaSootMethod;
import sootup.java.core.views.JavaView;

public final class SootUpRunner {
  private SootUpRunner() {}

  public static void main(String[] args) throws Exception {
    String entryClass = null;
    String entryMethod = null;
    List<String> classpath = new ArrayList<>();
    for (int index = 0; index < args.length; index++) {
      switch (args[index]) {
        case "--entry-class" -> entryClass = requireValue(args, ++index, "--entry-class");
        case "--entry-method" -> entryMethod = requireValue(args, ++index, "--entry-method");
        case "--classpath" -> classpath.add(requireValue(args, ++index, "--classpath"));
        default -> throw new IllegalArgumentException("Unknown argument: " + args[index]);
      }
    }
    if (entryClass == null || entryMethod == null || classpath.isEmpty()) {
      throw new IllegalArgumentException("Require --entry-class, --entry-method and at least one --classpath");
    }

    String combinedClasspath = String.join(File.pathSeparator, classpath);
    List<AnalysisInputLocation> inputs = List.of(new JavaClassPathAnalysisInputLocation(combinedClasspath));
    JavaView view = new JavaView(inputs);
    ClassType entryType = view.getIdentifierFactory().getClassType(entryClass);
    JavaSootClass sootClass = view.getClass(entryType).orElse(null);
    if (sootClass == null) {
      throw new IllegalArgumentException("Entry class not found in configured bytecode/classpath: " + entryClass);
    }
    List<MethodSignature> entryMethods = sootClass.getMethodsByName(entryMethod).stream()
        .filter(JavaSootMethod::isConcrete)
        .map(JavaSootMethod::getSignature)
        .toList();
    if (entryMethods.isEmpty()) {
      throw new IllegalArgumentException("Entry method not found or has no body: " + entryClass + "#" + entryMethod);
    }

    CallGraph graph = new ClassHierarchyAnalysisAlgorithm(view).initialize(entryMethods);
    Set<MethodSignature> allMethods = graph.getMethodSignatures();
    boolean hasUnresolvedTargets = allMethods.stream()
        .anyMatch(signature -> view.getClass(signature.getDeclClassType()).isEmpty());
    String calls = graph.getCalls().stream()
        .map(call -> "{\"source\":\"" + escape(call.sourceMethodSignature().toString())
            + "\",\"target\":\"" + escape(call.targetMethodSignature().toString())
            + "\",\"line\":" + call.getLineNumber() + "}")
        .collect(Collectors.joining(","));
    String methods = allMethods.stream().map(signature -> "\"" + escape(signature.toString()) + "\"")
        .collect(Collectors.joining(","));
    String entries = entryMethods.stream().map(signature -> "\"" + escape(signature.toString()) + "\"")
        .collect(Collectors.joining(","));
    String result = "{\"engine\":\"SootUp-4-CHA\",\"analysis_status\":\""
        + (hasUnresolvedTargets ? "PARTIAL" : "IMPLEMENTED")
        + "\",\"entry_signatures\":[" + entries + "],\"method_signatures\":[" + methods
        + "],\"call_count\":" + graph.callCount() + ",\"calls\":[" + calls + "]}";
    System.out.println(result);
  }

  private static String requireValue(String[] args, int index, String flag) {
    if (index >= args.length || args[index].isBlank()) {
      throw new IllegalArgumentException("Missing value for " + flag);
    }
    return args[index];
  }

  private static String escape(String value) {
    return value.replace("\\", "\\\\").replace("\"", "\\\"")
        .replace("\r", "\\r").replace("\n", "\\n");
  }
}