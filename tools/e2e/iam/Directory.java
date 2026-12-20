// 临时 LDAP 服务仅绑定回环地址，数据均为一次性合成。
import com.unboundid.ldap.listener.InMemoryDirectoryServer;
import com.unboundid.ldap.listener.InMemoryDirectoryServerConfig;
import com.unboundid.ldap.listener.InMemoryListenerConfig;
import java.net.InetAddress;
import java.util.concurrent.CountDownLatch;

class Directory {
    public static void main(String[] args) throws Exception {
        String base = "dc=lab,dc=invalid";
        var config = new InMemoryDirectoryServerConfig(base);
        config.setListenerConfigs(InMemoryListenerConfig.createLDAPConfig(
            "local", InetAddress.getByName("127.0.0.1"), 38139, null));
        config.addAdditionalBindCredentials("cn=reader," + base, System.getenv("LDAP_PASSWORD"));
        var server = new InMemoryDirectoryServer(config);
        server.add("dn: " + base, "objectClass: domain", "dc: lab");
        server.add("dn: ou=staff," + base, "objectClass: organizationalUnit", "ou: staff");
        server.add("dn: uid=frank,ou=staff," + base, "objectClass: inetOrgPerson", "uid: frank",
            "cn: Frank Ledger", "sn: Ledger", "givenName: Frank", "mail: frank@example.invalid",
            "userPassword: " + System.getenv("LDAP_USER_PASSWORD"));
        server.startListening();
        new CountDownLatch(1).await();
    }
}
