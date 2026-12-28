package shop;

import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;

class Orders {
    ResultSet find(Connection database, String customer) throws SQLException {
        Statement statement = database.createStatement();
        return statement.executeQuery("SELECT * FROM orders WHERE customer = '" + customer + "'");
    }
}
