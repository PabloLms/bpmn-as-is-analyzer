import java.io.File;
import org.camunda.bpm.model.bpmn.Bpmn;

/** Standalone Camunda 7 model validation without deploying or executing a process. */
class ValidateBpmn {
    public static void main(String[] args) {
        if (args.length == 0) throw new IllegalArgumentException("Expected at least one BPMN file");
        for (String path : args) {
            File file = new File(path);
            Bpmn.validateModel(Bpmn.readModelFromFile(file));
            System.out.println("OK " + file.getName());
        }
    }
}
